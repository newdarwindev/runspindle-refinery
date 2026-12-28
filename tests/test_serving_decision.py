"""Only synthetic metadata. No personal fixtures or provider traffic."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

from refinery import serving_decision as d
from tools import serving_decision as cli


def digest(token: str) -> str:
    return d.sha256(token.encode())


def sample() -> dict[str, Any]:
    doc: dict[str, Any] = json.loads(cli.DEFAULT.read_bytes())
    scope: dict[str, Any] = {k: digest(k) for k in d.SCOPE if k.endswith("_sha256")}
    scope.update(heldout_cases=40, model="fictional-model", generation=4)
    doc["scope"] = scope
    pin = d.identity(scope)
    subset = d.identity({k: scope[k] for k in d.WORKLOAD})
    for name in doc["attestations"]:
        doc["attestations"][name] = {
            "status": "reported",
            "scope_sha256": pin,
            "receipt_sha256": digest("gate-" + name),
            "timestamp_utc": "2026-12-01T12:00:00Z",
        }
    for i, (stage, role) in enumerate(d.STAGES.items(), 1):
        doc["traces"].append(
            {
                "stage": stage,
                "classification": "measured",
                "receipt_sha256": digest("trace-" + stage),
                "test_id": "fictional-test-" + stage,
                "model": scope["model"],
                "timestamp_utc": f"2026-12-01T12:00:0{i}.000Z",
                "scope_sha256": pin,
                "workload_sha256": subset,
                "artifact_sha256": scope[role + "_sha256"],
                "input_tokens": 1000 + i,
                "output_tokens": 10 + i,
                "metered_microusd": 100,
                "cash_charged_microusd": 0,
                "cumulative_microusd": 100 * i,
                "estimated_microusd": None,
            }
        )
    return doc


def check(doc: dict[str, Any]) -> dict[str, Any]:
    data = json.dumps(doc).encode()
    return d.review(data, expected_sha256=d.sha256(data))


class DecisionTests(unittest.TestCase):
    def test_default_has_one_upstream_and_a_prior_source_for_every_gate(self) -> None:
        decision = cli.register(cli.DEFAULT, cli.DEFAULT_SHA256)
        self.assertEqual(decision["first_stop"], "funding")
        self.assertEqual(decision["review"], "stopped")
        self.assertEqual(set(decision["tickets"]), {d.F14, d.F15, d.ADAPTER, d.H11})
        self.assertEqual(decision["evaluation"]["source"], d.F14)
        self.assertEqual(decision["evaluation"]["reused_by"], [d.F15, d.H11])
        self.assertEqual(decision["evaluation"]["matched_evaluations"], 0)
        self.assertEqual(set(decision["tickets"][d.H11]["depends_on"]), {d.F14, d.F15})
        self.assertEqual(decision["historical_trace"]["records"], [])
        self.assertIsNone(decision["historical_trace"]["metered_microusd"])
        sources = decision["prior_sources"]
        self.assertEqual(len(sources), 26)
        for ref, source in sources.items():
            self.assertEqual(
                set(source), {"source", "sha256", "class", "finding", "gates"}, ref
            )
            self.assertTrue(
                source["source"].startswith("https://github.com/newdarwindev/")
            )
            self.assertRegex(source["sha256"], "^[0-9a-f]{64}$")
            self.assertTrue(set(source["gates"]) <= set(d.GATES))
            self.assertNotIn("live", source["class"])
        for name, entry in decision["gates"].items():
            self.assertEqual(entry["status"], "missing")
            self.assertTrue(entry["prior_sources"], name)
            self.assertTrue(
                all(name in sources[x]["gates"] for x in entry["prior_sources"])
            )

    def test_even_complete_references_cannot_authorize_or_accept(self) -> None:
        doc = sample()
        actual = check(doc)
        self.assertEqual(actual["decision"], "deferred")
        self.assertEqual(actual["review"], "references_complete_pending_verification")
        self.assertEqual(actual["stop_reasons"], [])
        self.assertIsNone(actual["first_stop"])
        self.assertEqual(actual["api_ceiling_microusd"], 0)
        for field in (
            "api_dispatch_authorized",
            "service_accepted",
            "rollback_accepted",
        ):
            self.assertIs(actual[field], False)
        self.assertEqual(actual["historical_trace"]["metered_microusd"], 600)
        self.assertEqual(actual["historical_trace"]["cash_charged_microusd"], 0)
        self.assertEqual(actual["evaluation"]["matched_evaluations"], 1)
        self.assertNotIn("fictional-", json.dumps(actual))
        self.assertEqual(
            actual["historical_trace"]["records"][0]["test_id_sha256"],
            digest("fictional-test-overhead"),
        )
        doc["traces"][0]["cash_charged_microusd"] = None
        self.assertIsNone(check(doc)["historical_trace"]["cash_charged_microusd"])

    def test_upstream_quality_cannot_fill_serving_or_rollback(self) -> None:
        doc = sample()
        doc["traces"] = doc["traces"][:3]
        for name in ("owner_serving", "owner_rollback"):
            doc["attestations"][name] = None
        decision = check(doc)
        self.assertEqual(decision["evaluation"]["matched_evaluations"], 1)
        self.assertEqual(
            decision["evaluation"]["comparison"], "pending_independent_verification"
        )
        self.assertEqual(
            set(decision["stop_reasons"]),
            {
                "serving_trace",
                "preservation_trace",
                "rollback_trace",
                "owner_serving",
                "owner_rollback",
            },
        )
        for stage in ("serving", "preservation", "rollback"):
            self.assertIn(stage, decision["historical_trace"]["missing_stages"])

    def test_unknown_denied_missing_or_wrong_scope_stops_its_gate(self) -> None:
        for gate in d.GATES:
            for status in ("denied", "unknown", "missing", "unmatched"):
                doc = sample()
                proof = doc["attestations"][gate]
                if status == "missing":
                    doc["attestations"][gate] = None
                elif status == "unmatched":
                    proof["scope_sha256"] = digest("other")
                else:
                    proof["status"] = status
                actual = check(doc)
                self.assertIn(gate, actual["stop_reasons"])
                self.assertEqual(actual["gates"][gate]["status"], status)
                if gate in ("funding", "eligibility", "accounting"):
                    self.assertIsNone(actual["historical_trace"]["metered_microusd"])
                    self.assertIsNone(
                        actual["historical_trace"]["cash_charged_microusd"]
                    )

    def test_exact_scope_and_workload_pins_every_identity(self) -> None:
        for field in d.SCOPE:
            doc = sample()
            scope = doc["scope"]
            scope[field] = (
                digest("wrong")
                if field.endswith("_sha256")
                else ("alternate" if field == "model" else scope[field] + 1)
            )
            actual = check(doc)
            self.assertIn("unmatched", actual["historical_trace"]["problems"])
            self.assertEqual(actual["evaluation"]["matched_evaluations"], 0)
        for field in ("artifact_sha256", "model", "workload_sha256", "scope_sha256"):
            for row in range(6):
                doc = sample()
                doc["traces"][row][field] = digest("unmatched")
                self.assertIn("unmatched", check(doc)["historical_trace"]["problems"])

    def test_each_required_trace_field_must_be_present(self) -> None:
        for key in d.TRACE:
            if key in (
                "cash_charged_microusd",
                "estimated_microusd",
                "classification",
                "stage",
            ):
                continue
            doc = sample()
            doc["traces"][2][key] = None
            trace = check(doc)["historical_trace"]
            self.assertIn("missing", trace["problems"], key)
            self.assertIn(key, trace["records"][2]["missing_fields"])
            self.assertIsNone(trace["metered_microusd"])
        empty = sample()
        empty["traces"] = []
        self.assertIn("missing_pair", check(empty)["historical_trace"]["problems"])

    def test_estimates_and_scripted_costs_are_never_metering(self) -> None:
        for kind in ("estimated", "synthetic", "missing"):
            doc = sample()
            t = doc["traces"][1]
            t["classification"] = kind
            with self.assertRaises(ValueError):
                check(doc)
            t.update(
                metered_microusd=None,
                cumulative_microusd=None,
                cash_charged_microusd=None,
                estimated_microusd=400 if kind == "estimated" else None,
            )
            tr = check(doc)["historical_trace"]
            self.assertEqual(tr["records"][1]["status"], kind)
            self.assertIsNone(tr["metered_microusd"])
            self.assertIsNone(tr["cash_charged_microusd"])

    def test_duplicates_never_sum_even_across_roles(self) -> None:
        for field in ("test_id", "receipt_sha256", "stage"):
            doc = sample()
            doc["traces"][2][field] = doc["traces"][1][field]
            trace = check(doc)["historical_trace"]
            self.assertIn("duplicated", trace["problems"])
            self.assertIsNone(trace["metered_microusd"])
        doc = sample()
        both = doc["attestations"]["approval"]["receipt_sha256"]
        doc["attestations"]["owner_serving"]["receipt_sha256"] = both
        doc["traces"][-1]["receipt_sha256"] = both
        actual = check(doc)
        self.assertEqual(actual["gates"]["owner_serving"]["status"], "duplicated")
        self.assertEqual(
            actual["historical_trace"]["records"][-1]["status"], "duplicated"
        )

    def test_order_and_money_are_monotone(self) -> None:
        for key, value, reason in (
            ("timestamp_utc", "2026-12-28T14:12:56Z", "invalid_time"),
            ("timestamp_utc", "2026-11-01T00:00:00Z", "invalid_time"),
            ("metered_microusd", 101, "cost_conflict"),
            ("cumulative_microusd", 0, "cost_conflict"),
        ):
            doc = sample()
            doc["traces"][2][key] = value
            self.assertIn(reason, check(doc)["historical_trace"]["problems"])
        doc = sample()
        doc["traces"][3]["stage"], doc["traces"][4]["stage"] = "preservation", "serving"
        self.assertIn("stage_order", check(doc)["historical_trace"]["problems"])

    def test_refuse_wrong_permission_anonymous_extensions_and_malformed_types(
        self,
    ) -> None:
        table: tuple[tuple[str, str, tuple[Any, ...]], ...] = (
            ("root", "review_authorized", (False, 1, None)),
            ("root", "sanitized", (False, 1, None)),
            ("root", "api_ceiling_microusd", (False, 3_000_000, -1, 0.0)),
            ("root", "free_text", ("ignored",)),
            (
                "root",
                "as_of_utc",
                ("2025-02-29T00:00:00Z", "2026-01-01", "2025-01-01T00:00:00+00:00"),
            ),
            ("scope", "heldout_cases", (True, 0, 1001, 2.0)),
            ("scope", "generation", (0, -1, True)),
            (
                "scope",
                "candidate_sha256",
                (digest("predecessor_sha256"), digest("baseline_sha256"), "a" * 63),
            ),
            ("scope", "model", ("unsafe string", "", {}, False)),
            ("attestations", "extra", (None,)),
            ("trace", "classification", ("live", "fake", [])),
            ("trace", "stage", ("unlisted", {}, None)),
            ("trace", "receipt_sha256", ("X" * 64, "", ["digest"])),
            (
                "trace",
                "input_tokens",
                (False, -1, float("nan"), float("inf"), 1 << 63, 1.0),
            ),
            ("trace", "estimated_microusd", (1,)),
            ("trace", "cash_charged_microusd", (-1, True)),
            ("proof", "timestamp_utc", ("2030-01-01T00:00:00Z",)),
            ("proof", "status", ("accepted", True)),
        )
        for scope, key, values in table:
            for value in values:
                doc = sample()
                node: dict[str, Any] = {
                    "root": doc,
                    "trace": doc["traces"][0],
                    "proof": doc["attestations"]["funding"],
                }.get(scope, doc.get(scope, {}))
                node[key] = value
                with (
                    self.subTest(scope=scope, key=key, value=value),
                    self.assertRaisesRegex(ValueError, "^invalid serving review$"),
                ):
                    check(doc)

    def test_utf8_size_pin_duplicate_and_depth_rejection(self) -> None:
        good = cli.DEFAULT.read_bytes()
        with self.assertRaises(ValueError):
            d.review(good, expected_sha256="f" * 64)
        for data in (
            b"",
            b"\xff",
            b" " * d.LIMIT + b"x",
            b"[" * 10000,
            good + b"{}",
            good.replace(b'"funding":', b'"funding":null,"funding":'),
            good.replace(b'"version":', b'"version":null,"version":'),
        ):
            with self.assertRaises(ValueError):
                d.review(data, expected_sha256=d.sha256(data))

    def test_cli_and_pins_fail_closed_without_path_or_metadata_echo(self) -> None:
        def invoke(*args: str) -> subprocess.CompletedProcess[bytes]:
            return subprocess.run(
                [sys.executable, str(Path(cli.__file__)), *args],
                cwd=cli.ROOT,
                capture_output=True,
                timeout=10,
            )

        default = invoke()
        self.assertEqual(default.returncode, 78)
        self.assertEqual(
            json.loads(default.stdout), cli.register(cli.DEFAULT, cli.DEFAULT_SHA256)
        )
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sensitive-name"
            raw = json.dumps(sample()).encode()
            path.write_bytes(raw)
            accepted = invoke("--snapshot", str(path), "--sha256", d.sha256(raw))
            self.assertEqual(accepted.returncode, 78)
            self.assertNotIn(b"fictional-model", accepted.stdout)
            link = path.with_suffix(".link")
            link.symlink_to(path)
            pipe = path.with_suffix(".pipe")
            os.mkfifo(pipe)
            for name in (link, pipe, Path(tmp), path.with_suffix(".absent")):
                with self.assertRaises((ValueError, OSError)):
                    cli.read(name)
            with patch.object(cli, "HISTORY", path), self.assertRaises(ValueError):
                cli.register(cli.DEFAULT, cli.DEFAULT_SHA256)
            for args in (
                ("--extra", "sensitive-name"),
                (
                    "--sha256",
                    d.sha256(raw),
                    "--sha256",
                    d.sha256(raw),
                    "--snapshot",
                    str(path),
                ),
                ("--snapshot", str(path)),
                ("--sha256", d.sha256(raw)),
                ("--snapshot", str(path), "--sha256", "0" * 64),
            ):
                failed = invoke(*args)
                self.assertEqual(failed.returncode, 2)
                self.assertEqual(failed.stderr, b"")
                self.assertNotIn(b"sensitive-name", failed.stdout)
                self.assertEqual(json.loads(failed.stdout)["decision"], "blocked")
