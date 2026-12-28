"""Local protocol tests. Never invoke a real meter, provider or credential."""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest.mock import patch

from tools import serving_campaign as c
from tools import serving_packets as task


def answer(data: dict[str, Any]) -> dict[str, Any]:
    usage = {"input": data["input"] - data["cached"], "output": data["output"]}
    if data["cached"]:
        usage["input_cached_tokens"] = data["cached"]
    trace = task.digest(("fixture-evaluation" + data["receipt"]).encode())[:32]
    return {
        "synthetic": False,
        "environment": "fixture-evaluation",
        "session": "ND-API-04-20000101-serving-packets-v1",
        "trace": trace,
        "observation": task.digest(trace.encode())[:16],
        "usage": usage,
        "langfuse_usd": (
            usage["input"] * 100 + data["cached"] * 10 + data["output"] * 500
        )
        / 1e9,
    }


class Fixture:
    def __init__(self, path: Path):
        self.path = path
        self.submitted: list[dict[str, Any]] = []
        self.posts = 0
        self.failure = ""
        self.events: list[str] = []

    def post_once(self, *, endpoint: str, body: bytes, timeout: int) -> dict[str, Any]:
        self.posts += 1
        self.events.append("post")
        rows = [json.loads(x) for x in self.path.read_bytes().splitlines()]
        if (
            endpoint != "https://api.openai.com/v1/responses"
            or timeout != 90
            or rows[-1]["event"] != "reserved"
            or rows[-1]["request_sha256"] != task.digest(body)
            or rows[-1]["reserved_nanousd"] != 632048000
            or rows[-1]["batch"] != self.posts
        ):
            raise AssertionError("bad reservation")
        if self.failure == "crash":
            raise KeyboardInterrupt
        if self.failure == "timeout":
            raise TimeoutError("forbidden-free-text")
        packets = json.loads(json.loads(body)["input"])
        advice = task.encode({p["id"]: "hold" for p in packets}).decode()
        if self.failure == "invalid":
            advice = "forbidden-free-text"
        unique = 1 if self.failure == "duplicate" else self.posts
        return {
            "id": f"resp_private_{unique}",
            "model": "gpt-6-luna",
            "service_tier": "default",
            "status": "completed",
            "created_at": 1798466400,
            "output": [
                {
                    "type": "message",
                    "status": "completed",
                    "role": "assistant",
                    "content": [{"type": "output_text", "text": advice}],
                }
            ],
            "usage": {
                "input_tokens": 1002,
                "input_tokens_details": {
                    "cached_tokens": 0 if self.posts == 1 else 100
                },
                "output_tokens": 10,
                "output_tokens_details": {"reasoning_tokens": 2},
                "total_tokens": 1012,
            },
        }

    def meter(
        self, argv: list[str], **kwargs: Any
    ) -> subprocess.CompletedProcess[bytes]:
        self.events.append("meter")
        data = json.loads(kwargs["input"])
        if (
            set(data)
            != {"worker", "run", "receipt", "model", "input", "output", "cached"}
            or data["worker"] != 4
        ):
            raise AssertionError("unapproved meter payload")
        if "forbidden" in str(kwargs["env"]) or len(argv) != 1:
            raise AssertionError("unexpected process arguments")
        self.submitted.append(data)
        reply = answer(data)
        if self.failure == "unpriced":
            reply["langfuse_usd"] = None
        if self.failure == "lost":
            raise TimeoutError("forbidden-free-text")
        return subprocess.CompletedProcess(argv, 0, task.encode(reply), b"")


class CampaignTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        exe = self.root / "unreachable"
        exe.write_text("#!/bin/sh\nexit 77\n")
        exe.chmod(0o700)
        prices = self.root / "prices.json"
        rates = {"input": 1e-7, "input_cached_tokens": 1e-8, "output": 5e-7}
        model = {
            "modelName": "gpt-6-luna",
            "prices": {k: {"price": v} for k, v in rates.items()},
            "pricingTiers": [
                {
                    "isDefault": True,
                    "name": "Standard",
                    "conditions": [],
                    "prices": rates,
                }
            ],
        }
        prices.write_bytes(task.encode({"complete": True, "model": model}))
        self.meter = c.Meter(
            exe,
            task.digest(exe.read_bytes()),
            prices,
            task.digest(prices.read_bytes()),
            session="ND-API-04-20000101-serving-packets-v1",
            environment="fixture-evaluation",
        )
        self.ledger = self.root / c.NAME
        self.fixture = Fixture(self.ledger)
        mocked = patch.object(subprocess, "run", side_effect=self.fixture.meter)
        mocked.start()
        self.addCleanup(mocked.stop)

    def campaign(self, fail: str = "") -> dict[str, Any]:
        self.fixture.failure = fail
        with patch.dict(os.environ, {"TEST_PRIVATE": "forbidden"}):
            report = c.run(self.root, self.meter, self.fixture)
        self.assertNotIn(b"forbidden-free-text", self.ledger.read_bytes())
        self.assertNotIn(b"resp_private", self.ledger.read_bytes())
        self.assertNotIn("resp_private", str(report))
        self.assertEqual(report, c.inspect(self.root, self.meter))
        return report

    def test_standard_pipeline_cross_checks_each_return_before_next_post(self) -> None:
        result = self.campaign()
        self.assertEqual(result["state"], "completed")
        self.assertEqual(self.fixture.events, ["post", "meter"] * 4)
        self.assertEqual(len(result["receipts"]), 4)
        self.assertEqual(result["model"]["overall"]["missed_rollbacks"]["count"], 24)
        self.assertEqual(result["model"]["observed"], 96)
        self.assertEqual(result["settled_nanousd"], 105200 + 96200 * 3)
        self.assertEqual(
            result["remaining_after_reservations_nanousd"], 3_000_000_000 - 393800
        )
        self.assertFalse(result["service_accepted"])
        self.assertEqual(self.ledger.stat().st_mode & 0o777, 0o600)
        for i, x in enumerate(self.fixture.submitted, 1):
            self.assertEqual(x["receipt"], task.digest(f"resp_private_{i}".encode()))
        with self.assertRaises(FileExistsError):
            c.run(self.root, self.meter, self.fixture)
        self.assertEqual(self.fixture.posts, 4)

    def test_invalid_answer_still_metered_no_retry(self) -> None:
        result = self.campaign("invalid")
        self.assertEqual(result["state"], "invalid_answer_no_retry")
        self.assertEqual(result["model"]["overall"]["invalid"]["count"], 24)
        self.assertEqual(result["model"]["unobserved"], 72)
        self.assertEqual(result["settled_nanousd"], 105200)
        self.assertEqual(self.fixture.events, ["post", "meter"])

    def test_unknown_after_dispatch_is_not_free_or_retryable(self) -> None:
        result = self.campaign("timeout")
        self.assertEqual(result["state"], "uncertain_no_replay")
        self.assertEqual(result["unresolved_reservation_nanousd"], 632048000)
        self.assertEqual(result["remaining_after_reservations_nanousd"], 2367952000)
        self.assertEqual(result["model"]["observed"], 0)
        self.assertEqual(result, c.inspect(self.root, self.meter, reconcile_meter=True))
        self.assertEqual(self.fixture.events, ["post"])

    def test_interruption_survives_restart_and_fences_new_run(self) -> None:
        with self.assertRaises(KeyboardInterrupt):
            self.campaign("crash")
        report = c.inspect(self.root, self.meter)
        self.assertEqual(report["state"], "uncertain_no_replay")
        with self.assertRaises(FileExistsError):
            self.campaign()
        self.assertEqual(self.fixture.posts, 1)

    def test_duplicate_receipt_keeps_second_reservation(self) -> None:
        result = self.campaign("duplicate")
        self.assertEqual(result["state"], "uncertain_no_replay")
        self.assertEqual(len(result["receipts"]), 1)
        self.assertEqual(result["unresolved_reservation_nanousd"], 632048000)
        self.assertEqual(self.fixture.events, ["post", "meter", "post"])

    def test_meter_retry_only_resubmits_identical_input(self) -> None:
        result = self.campaign("lost")
        self.assertEqual(result["state"], "meter_pending")
        self.assertEqual(result["model"]["observed"], 0)
        self.assertEqual(result["meter_pending"], self.fixture.submitted[0])
        self.fixture.failure = ""
        settled = c.inspect(
            self.root,
            self.meter,
            reconcile_meter=True,
            expected_head=result["journal_sha256_head"],
        )
        self.assertEqual(settled["state"], "stopped")
        self.assertEqual(settled["model"]["observed"], 24)
        self.assertEqual(settled["settled_nanousd"], 105200)
        self.assertEqual(self.fixture.submitted[0], self.fixture.submitted[1])
        self.assertEqual(
            c.inspect(self.root, self.meter, reconcile_meter=True), settled
        )
        self.assertEqual(self.fixture.events, ["post", "meter", "meter"])

    def test_pending_submission_requires_separate_journal_commitment(self) -> None:
        result = self.campaign("lost")
        self.fixture.failure = ""
        original = self.ledger.read_bytes()
        for pin in (None, "0" * 64):
            with self.assertRaises(ValueError):
                c.inspect(
                    self.root, self.meter, reconcile_meter=True, expected_head=pin
                )
        # A well-formed last record with a substituted receipt still parses.
        old_digest = self.fixture.submitted[0]["receipt"].encode()
        self.ledger.write_bytes(original.replace(old_digest, b"1" * 64))
        self.assertEqual(c.inspect(self.root, self.meter)["state"], "meter_pending")
        with self.assertRaises(ValueError):
            c.inspect(
                self.root,
                self.meter,
                reconcile_meter=True,
                expected_head=result["journal_sha256_head"],
            )
        self.assertEqual(self.fixture.events, ["post", "meter"])

    def test_worker_labels_checked_before_reservation(self) -> None:
        for pins in (
            replace(self.meter, session="ND-API-03-20000101-serving-packets-v1"),
            replace(self.meter, session="ND-API-04-20000101-other"),
            replace(self.meter, environment=""),
            replace(self.meter, environment="fixture-evaluation\n"),
        ):
            with self.assertRaises(ValueError):
                c.run(self.root, pins, self.fixture)
        self.assertFalse(self.fixture.events)
        self.assertFalse(self.ledger.exists())

    def test_unpriced_readback_cannot_release_hold(self) -> None:
        report = self.campaign("unpriced")
        self.assertEqual(report["state"], "meter_pending")
        self.assertEqual(report["unresolved_reservation_nanousd"], c.RESERVATION)
        self.assertEqual(report["settled_nanousd"], 0)
        self.assertEqual(self.fixture.events, ["post", "meter"])

    def test_meter_identity_cost_and_cached_input_fail_closed(self) -> None:
        x = {
            "worker": 4,
            "run": "serving-packets-v1",
            "model": "gpt-6-luna",
            "receipt": "0" * 64,
            "input": 1002,
            "cached": 100,
            "output": 10,
        }
        v: Any
        valid = answer(x)
        self.assertEqual(
            c.verify_readback(self.meter, x, task.encode(valid))["cost_nanousd"], 96200
        )
        for k, v in (
            ("synthetic", True),
            ("synthetic", 0),
            ("trace", "bad"),
            ("session", "bad"),
            ("observation", "bad"),
            ("environment", "fixture-synthetic"),
            ("langfuse_usd", 0.01),
            ("langfuse_usd", False),
            ("langfuse_usd", 0),
            ("extra", 0),
            ("usage", {"input": 1002, "output": 10}),
        ):
            with self.subTest(k=k), self.assertRaises(ValueError):
                c.verify_readback(self.meter, x, task.encode({**valid, k: v}))
        for k, v in (
            ("worker", 1),
            ("worker", True),
            ("receipt", "raw"),
            ("model", "unsupported"),
            ("run", "test"),
            ("input", True),
            ("cached", 1003),
            ("output", 2049),
            ("extra", None),
        ):
            with self.subTest(k=k), self.assertRaises(ValueError):
                self.meter.submit({**x, k: v})
        with self.assertRaises(ValueError):
            c.verify_readback(
                self.meter, x, task.encode(valid)[:-1] + b',"synthetic":false}'
            )
        self.assertFalse(self.fixture.events)

    def test_cannot_launch_with_drifted_meter_or_prices(self) -> None:
        for p in (self.meter.prices, self.meter.executable):
            original = p.read_bytes()
            p.write_bytes(original + b" ")
            with self.assertRaises(ValueError):
                self.campaign()
            p.write_bytes(original)
        self.assertFalse(self.fixture.events)
        self.assertFalse(self.ledger.exists())

    def test_permission_and_link_violations_block_before_dispatch(self) -> None:
        self.root.chmod(0o755)
        with self.assertRaises(ValueError):
            self.campaign()
        self.root.chmod(0o700)
        self.ledger.symlink_to(self.meter.executable)
        with self.assertRaises(OSError):
            self.campaign()
        self.assertFalse(self.fixture.events)

    def test_journal_drift_never_causes_meter_replay(self) -> None:
        self.campaign("lost")
        previous = self.ledger.read_bytes()
        for changed in (
            previous[:-1],
            previous.replace(b'"batch":1', b'"batch":2'),
            previous.replace(b'"input":1002', b'"input":true'),
            previous + b"{}\n",
        ):
            self.ledger.write_bytes(changed)
            with self.assertRaises((KeyError, ValueError)):
                c.inspect(self.root, self.meter, reconcile_meter=True)
        self.assertEqual(self.fixture.events, ["post", "meter"])

    def test_provider_counts_and_model_are_strict(self) -> None:
        v: Any
        response: dict[str, Any] = {
            "model": "gpt-6-luna",
            "service_tier": "default",
            "id": "resp_fixture",
            "usage": {
                "input_tokens": 20,
                "output_tokens": 5,
                "total_tokens": 25,
                "input_tokens_details": {"cached_tokens": 12},
            },
        }
        self.assertEqual(
            c.response_receipt(response)["receipt"], task.digest(b"resp_fixture")
        )
        for k, v in (
            ("model", "other"),
            ("service_tier", "fast"),
            ("id", "unsafe data"),
        ):
            with self.assertRaises(ValueError):
                c.response_receipt({**response, k: v})
        for k, v in (
            ("input_tokens", 1.0),
            ("total_tokens", 26),
            ("output_tokens", False),
            ("input_tokens_details", {"cached_tokens": 21}),
        ):
            with self.assertRaises(ValueError):
                c.response_receipt(
                    {**response, "usage": {**dict(response["usage"]), k: v}}
                )

    def test_one_message_with_optional_reasoning_only(self) -> None:
        batch = task.batches(task.cases())[0]
        choices = {r.name: "hold" for r in batch}
        message = {
            "type": "message",
            "role": "assistant",
            "status": "completed",
            "content": [{"type": "output_text", "text": task.encode(choices).decode()}],
        }
        self.assertEqual(
            c._advice(
                {"status": "completed", "output": [{"type": "reasoning"}, message]},
                batch,
            ),
            choices,
        )
        for items in (
            [message, message],
            [{"type": "function_call"}, message],
            [message, {"type": "reasoning"}],
        ):
            with self.assertRaises(ValueError):
                c._advice({"status": "completed", "output": items}, batch)

    def test_fsync_failure_does_not_send_anything(self) -> None:
        with (
            patch.object(os, "fsync", side_effect=OSError("unavailable")),
            self.assertRaises(OSError),
        ):
            self.campaign()
        self.assertFalse(self.fixture.events)
