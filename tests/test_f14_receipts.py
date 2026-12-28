"""Worker 1 accounting, cost precision and workload isolation without a network."""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import unittest
from dataclasses import asdict, replace
from pathlib import Path
from typing import Any
from unittest.mock import patch

from refinery import f14_receipts as billing
from refinery import gepa_codec
from refinery.dspy_optimizer import canonical
from refinery.f14_meter import LangfuseMeter, inspect_sample
from refinery.f14_quality import Record, freeze
from refinery.f14_receipts import (
    BOUND,
    INPUT_MAX,
    MODEL,
    OUTPUT_MAX,
    RECEIPT_SCHEMA,
    RESERVE,
    MeterEvent,
    Receipt,
    check_synthetic,
    pricing,
    reconcile,
    run_slug,
    utc,
    workload,
)
from refinery.lineage import digest
from refinery.storage import Store
from tests.f14_support import NOW, component_evidence, readback, sha
from tools.f14_quality import audit


class ReceiptsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.store: Any = Store(":memory:")
        self.addCleanup(self.store.close)
        self.study = freeze(self.store)
        self.scope = sha("fixture-scope")
        self.work = workload(self.study, sha("compiled"))
        self.event = MeterEvent(1, run_slug(self.scope), sha("id"), MODEL, 200, 0, 50)

    def rows(self) -> list[Record]:
        result = []
        for n, item in enumerate(self.work, 1):
            event = replace(self.event, receipt=sha("fixture-" + item.test_id))
            row = Receipt(
                item.test_id,
                MODEL,
                NOW,
                200,
                0,
                50,
                900_000,
                n * 900_000,
                event.receipt,
                item.request_sha256,
                sha("answer"),
                self.scope,
                40,
                "langfuse_modeled",
                readback(event),
            )
            result.append(asdict(row))
        return result

    def check(self, rows: list[Any]) -> Record:
        return reconcile(
            self.work, self.scope, rows, earliest=utc(NOW), latest=utc(NOW)
        )

    def test_bounds_and_estimates_cover_one_evaluation(self) -> None:
        prices = pricing()
        self.assertEqual(prices["combined_input_tokens"], 200_000)
        self.assertEqual(prices["combined_output_tokens"], 100_000)
        alt = prices["alternatives"]
        self.assertEqual(alt[MODEL]["estimated_usd_micros"], 1_400_000)
        self.assertEqual(alt["gpt-6.3-astra"]["estimated_usd_micros"], 5_600_000)
        self.assertEqual(
            alt[MODEL]["equal_volume_per_arm_estimate"]["usd_micros"], 700_000
        )
        self.assertEqual(RESERVE.cost_microunits, 9216)
        self.assertEqual(BOUND.cost_microunits, 92_160)
        self.assertEqual(prices["bounded_run"]["each_arm"]["usd_micros_max"], 46_080)
        self.assertEqual(prices["bounded_run"]["retries"], 0)
        self.assertEqual(prices["bounded_run"]["concurrency"], 1)
        self.assertLess(BOUND.cost_microunits, 8_000_000)
        self.assertEqual(prices["proposal_ceiling_usd_micros"], 8_000_000)
        self.assertEqual(prices["portfolio_ceiling_usd_micros"], 27_000_000)
        self.assertNotIn("grant", json.dumps(prices))
        self.assertNotIn("cash", json.dumps(prices))

    def test_paired_payloads_differ_only_in_instructions_and_identity(self) -> None:
        self.assertEqual(len(self.work), 10)
        self.assertEqual(len({w.request_sha256 for w in self.work}), 10)
        for i, (a, b) in enumerate(zip(self.work[:5], self.work[5:], strict=True)):
            left, right = json.loads(a.body), json.loads(b.body)
            self.assertEqual(left.pop("instructions"), gepa_codec.INITIAL)
            self.assertEqual(right.pop("instructions"), self.study.instruction)
            self.assertEqual(left, right)
            self.assertNotEqual(a.artifact_sha256, b.artifact_sha256)
            self.assertEqual(a.source_sha256, b.source_sha256)
            self.assertEqual(left["model"], MODEL)
            self.assertEqual(left["max_output_tokens"], OUTPUT_MAX)
            self.assertFalse(left["store"])
            self.assertFalse(left["stream"])
            self.assertEqual(left["tools"], [])
            self.assertEqual(left["tool_choice"], "none")
            self.assertEqual(left["service_tier"], "default")
            case = json.loads(left["input"])
            self.assertEqual(
                case["source"], self.study.heldout[i].source.content.decode()
            )
            self.assertEqual(
                set(case), {"output_id", "revision", "source_sha256", "source"}
            )
            self.assertNotIn("gold", left["input"])
            self.assertNotIn("D00", left["input"])
        for invalid in (
            "bad",
            gepa_codec.baseline_artifact(),
            digest(self.study.instruction.encode()),
        ):
            with self.assertRaises(ValueError):
                workload(self.study, invalid)

    def test_priced_cache_and_rounding_use_total_input_once(self) -> None:
        event = replace(self.event, cached=17)
        response = readback(event)
        self.assertEqual(
            response["usage"], {"input": 183, "input_cached_tokens": 17, "output": 50}
        )
        self.assertEqual(event.validate(response), 867_700)
        row = billing.receipt(self.rows()[0])
        self.assertEqual(replace(row, langfuse_usd_nanos=867_700).ledger_micros, 868)
        self.assertEqual(replace(row, langfuse_usd_nanos=867_001).ledger_micros, 868)
        self.assertEqual(replace(row, langfuse_usd_nanos=867_000).ledger_micros, 867)
        response["langfuse_usd"] += 1e-18
        self.assertEqual(event.validate(response), 867_700)
        for value in (0, None, True, "0.0008677", 0.000867701, 0.0009, 0.0005):
            with self.subTest(value=value), self.assertRaises(ValueError):
                event.validate(dict(response, langfuse_usd=value))

    def test_meter_identity_model_usage_and_synthetic_isolation(self) -> None:
        event = self.event
        result = readback(event)
        for field, value in (
            ("worker", 2),
            ("worker", True),
            ("run", "check"),
            ("run", "f14-TOO-SHORT"),
            ("receipt", "id"),
            ("model", "gpt-6.3-astra"),
            ("input", True),
            ("input", INPUT_MAX + 1),
            ("output", OUTPUT_MAX + 1),
            ("cached", -1),
            ("cached", 201),
            ("input", 0),
        ):
            with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                updates: Record = {field: value}
                replace(event, **updates).validate(result)
        for change in (
            {"session": "ND-API-02-20261228-" + event.run},
            {"environment": "nd-api-synthetic"},
            {"synthetic": True},
            {"synthetic": 0},
            {"trace": "0" * 32},
            {"observation": "0" * 16},
            {"usage": {"input": 201, "output": 50}},
            {"unapproved": "forbidden"},
        ):
            with self.subTest(change=change), self.assertRaises(ValueError):
                event.validate(dict(result, **change))
        with self.assertRaises(ValueError):
            check_synthetic(result)

    def test_worker_sample_is_read_only_and_never_a_real_receipt(self) -> None:
        sample = {
            "session": "ND-API-01-20261228-check",
            "trace": sha("nd-api-synthetic" + sha("1check"))[:32],
            "environment": "nd-api-synthetic",
            "usage": {"input": 10, "output": 2},
            "langfuse_usd": 0.00004,
            "synthetic": True,
        }
        sample["observation"] = sha(str(sample["trace"]))[:16]
        with (
            tempfile.TemporaryDirectory() as root,
            patch.object(subprocess, "run") as submit,
        ):
            path = Path(root) / "fixture.jsonl"
            path.write_bytes(canonical(sample) + b"\n")
            inspect_sample(path)
            with self.assertRaises(ValueError):
                self.event.validate(sample)
            path.write_bytes(path.read_bytes() * 2)
            with self.assertRaises(ValueError):
                inspect_sample(path)
            submit.assert_not_called()

    def test_wrapper_uses_stdin_only_pinned_file_and_bounded_failures(self) -> None:
        with (
            tempfile.TemporaryDirectory() as root,
            patch.object(subprocess, "run") as process,
        ):
            path = (Path(root) / "fixture").resolve()
            path.write_bytes(b"fixture, intentionally never executed")
            path.chmod(0o700)
            meter = LangfuseMeter(path, digest(path.read_bytes()))
            expected = readback(self.event)
            process.return_value = subprocess.CompletedProcess(
                [], 0, canonical(expected)
            )
            with patch.dict(os.environ, {"F14_UNRELATED": "redact"}):
                self.assertEqual(meter.submit(self.event), expected)
            args, kwargs = process.call_args
            self.assertEqual(args, ([str(path)],))
            self.assertEqual(json.loads(kwargs["input"]), asdict(self.event))
            self.assertEqual(
                set(json.loads(kwargs["input"])),
                {"worker", "run", "receipt", "input", "cached", "output", "model"},
            )
            self.assertNotIn("F14_UNRELATED", kwargs["env"])
            self.assertEqual(kwargs["timeout"], 45)
            self.assertEqual(kwargs["stderr"], subprocess.DEVNULL)
            for result in (
                subprocess.CompletedProcess([], 1, b"private detail"),
                subprocess.CompletedProcess([], 0, b"not-json"),
                subprocess.CompletedProcess([], 0, b" " * 4097),
            ):
                process.return_value = result
                with self.assertRaises(ValueError):
                    meter.submit(self.event)
            process.side_effect = subprocess.TimeoutExpired("fixture", 45)
            with self.assertRaises(ValueError):
                meter.submit(self.event)
            process.reset_mock()
            path.write_bytes(b"changed")
            with self.assertRaises(ValueError):
                meter.submit(self.event)
            path.chmod(0o777)
            with self.assertRaises(ValueError):
                LangfuseMeter(path, digest(path.read_bytes())).submit(self.event)
            process.assert_not_called()

    def test_matched_rows_report_usage_and_modeled_cost_without_authenticating_files(
        self,
    ) -> None:
        result = self.check(self.rows())
        self.assertTrue(result["matched"])
        self.assertFalse(result["authenticated"])
        self.assertEqual(result["total"]["langfuse_usd_nanos"], 9_000_000)
        self.assertEqual(result["total"]["langfuse_usd"], 0.009)
        self.assertEqual(result["arms"]["baseline"]["input_tokens"], 1000)
        self.assertEqual(result["arms"]["candidate"]["output_tokens"], 250)
        self.assertEqual(result["arms"]["candidate"]["calls"], 5)
        self.assertNotIn("cash", json.dumps(result))
        self.assertNotIn("grant", json.dumps(result))
        self.assertEqual(result["issues"], {})

    def test_missing_duplicate_unmatched_estimated_or_invalid_blocks_paired_totals(
        self,
    ) -> None:
        rows = self.rows()
        for modified, key in (
            ([], "missing"),
            (rows[:-1], "missing"),
            (rows + [rows[0]], "duplicate"),
            (rows + [None], "unmatched"),
            (rows + [{"test_id": "different"}], "unmatched"),
            (
                [*rows[:-1], dict(rows[-1], receipt_ref=rows[0]["receipt_ref"])],
                "duplicate",
            ),
            ([*rows[:-1], dict(rows[-1], evidence_class="estimated")], "estimated"),
            ([*rows[:-1], dict(rows[-1], input_tokens=None)], "missing_fields"),
            (list(reversed(rows)), "invalid"),
        ):
            with self.subTest(key=key):
                result = self.check(modified)
                self.assertFalse(result["matched"])
                self.assertGreater(result["issues"][key], 0)
                self.assertIsNone(result["total"]["langfuse_usd_nanos"])
                self.assertIsNone(result["arms"]["candidate"]["calls"])
                self.assertIsNone(result["receipt_set_sha256"])
        self.assertEqual(
            self.check([])["missing_test_ids"], sorted(r["test_id"] for r in rows)
        )
        self.assertEqual(self.check(rows[:-1])["valid_rows"], 9)

    def test_invalid_order_attribution_timing_counts_or_cost_never_qualify(
        self,
    ) -> None:
        rows = self.rows()
        changes = {
            "model": "gpt-6.3-astra",
            "scope_sha256": sha("changed"),
            "request_sha256": sha("else"),
            "answer_sha256": "missing",
            "receipt_ref": "raw-id",
            "timestamp": "2026-12-28T15:30:01Z",
            "input_tokens": True,
            "output_tokens": OUTPUT_MAX + 1,
            "cached_input_tokens": 201,
            "langfuse_usd_nanos": 900_001,
            "cumulative_usd_nanos": 9_000_001,
            "latency_ms": -1,
            "evidence_class": "measured",
            "extra": "context",
            "langfuse": dict(rows[-1]["langfuse"], synthetic=True),
        }
        for key, value in changes.items():
            with self.subTest(key=key):
                result = self.check([*rows[:-1], dict(rows[-1], **{key: value})])
                self.assertFalse(result["matched"])
                self.assertEqual(result["issues"]["invalid"], 1)
        exhausted = self.check([dict(r, latency_ms=BOUND.time_ms // 10) for r in rows])
        self.assertEqual(exhausted["issues"], {"time_exhausted": 1})
        overdue = self.check([*rows[:-1], dict(rows[-1], latency_ms=30_001)])
        self.assertEqual(overdue["issues"], {"time_exhausted": 1})
        impossible = self.check([dict(row, latency_ms=100) for row in rows])
        self.assertEqual(impossible["issues"], {"impossible_duration": 1})
        for altered in (
            self.work[:-1],
            tuple(reversed(self.work)),
            self.work[:-1] + (self.work[0],),
        ):
            with self.assertRaises(ValueError):
                reconcile(altered, self.scope, rows, earliest=0, latest=1)
        for malformed in (
            "2026-12-28",
            "2026-12-28T15:30:00+00:00",
            "2026-02-30T12:00:00Z",
        ):
            with self.assertRaises(ValueError):
                utc(malformed)
        with self.assertRaises(ValueError):
            self.check(rows * 3)
        with self.assertRaises(ValueError):
            reconcile(
                self.work, self.scope, rows, earliest=0, latest=BOUND.time_ms // 1000
            )

    def test_audit_validates_native_shape_before_matching(self) -> None:
        raw = component_evidence()
        compiled = json.loads(raw)["runs"][0]["measurement"]["candidate_sha256"]
        self.work = workload(self.study, compiled)
        envelope = {
            "schema": RECEIPT_SCHEMA,
            "scope_sha256": self.scope,
            "started_utc": NOW,
            "ended_utc": NOW,
            "receipts": self.rows(),
        }
        result = audit(self.study, canonical(envelope), raw)
        self.assertTrue(result["matched"])
        self.assertFalse(result["authenticated"])
        for invalid in (
            dict(envelope, unapproved=True),
            dict(envelope, ended_utc="2026-12-28T17:00:00Z"),
        ):
            with self.assertRaises(ValueError):
                audit(self.study, canonical(invalid), raw)
        with self.assertRaises(ValueError):
            audit(self.study, canonical(envelope), b"{}")
