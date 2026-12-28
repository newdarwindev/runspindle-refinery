"""Independent SQL cross-check, denominator, label separation and lock tests."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from collections import Counter
from copy import deepcopy
from pathlib import Path
from typing import Any
from unittest.mock import patch

from tools import serving_benchmark as benchmark
from tools import serving_packets as task


class PacketTest(unittest.TestCase):
    def setUp(self) -> None:
        self.rows = task.cases()
        self.by_name = {r.name: r.expected for r in self.rows}
        self.batch = task.batches(self.rows)[0]
        self.answers = {r.name: r.expected for r in self.batch}

    def test_frozen_expected_decisions_checked_twice(self) -> None:
        self.assertEqual(benchmark.qualify()[0], self.rows)
        self.assertEqual(
            Counter(self.by_name.values()), {"approve": 12, "hold": 60, "rollback": 24}
        )
        self.assertEqual(task.cross_check(self.rows), self.by_name)
        for r in self.rows:
            self.assertEqual(task.validate(r.packet), r.expected, r.name)

    def test_frozen_inputs_and_oracle_cannot_drift(self) -> None:
        for key in ("TABLE", "LOCK", "ORACLE"):
            with self.subTest(key=key), tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / "changed"
                path.write_bytes(getattr(task, key).read_bytes() + b" ")
                with patch.object(task, key, path), self.assertRaises(ValueError):
                    benchmark.qualify()
        for name, value in (
            ("MAX_INPUT", 1),
            ("POLICY", "allow"),
            ("MODEL", "wrong"),
            ("OUTPUT_LIMIT", 1024),
        ):
            with (
                self.subTest(name=name),
                patch.object(task, name, value),
                self.assertRaises(ValueError),
            ):
                benchmark.qualify()
        for name, result in (("validate", "approve"), ("cross_check", {})):
            with (
                patch.object(task, name, return_value=result),
                self.assertRaises(ValueError),
            ):
                benchmark.qualify()

    def test_only_observations_and_rule_reach_request(self) -> None:
        requests = task.batches(self.rows)
        seen: set[str] = set()
        self.assertEqual(len(requests), 4)
        for batch in requests:
            self.assertEqual(
                Counter((r.phase, r.condition) for r in batch),
                {(p, c): 3 for p in task.PHASES for c in task.CONDITIONS},
            )
            raw = task.request(batch)
            self.assertEqual(
                raw,
                task.request(
                    tuple(task.Case(r.packet, "unused", "changed") for r in batch)
                ),
            )
            payload = json.loads(raw)
            self.assertEqual(payload["tools"], [])
            self.assertIs(payload["store"], False)
            self.assertEqual(payload["service_tier"], "default")
            self.assertEqual(payload["max_output_tokens"], 2048)
            self.assertEqual(payload["reasoning"], {"effort": "none"})
            packets = json.loads(payload["input"])
            self.assertEqual(packets, [r.packet for r in batch])
            names = {p["id"] for p in packets}
            self.assertFalse(seen.intersection(names))
            seen.update(names)
            fmt = payload["text"]["format"]
            self.assertTrue(fmt["strict"])
            self.assertEqual(set(fmt["schema"]["required"]), names)
            self.assertEqual(set(fmt["schema"]["properties"]), names)
            self.assertFalse(fmt["schema"]["additionalProperties"])
            self.assertNotIn('"expected"', payload["input"])
            self.assertNotIn('"condition"', payload["input"])
        self.assertEqual(seen, set(self.by_name))

    def test_wire_budget_independent_of_heuristic(self) -> None:
        self.assertEqual(task.BOUND, 632048)
        plan = task.manifest(self.rows)
        self.assertEqual(plan["campaign_max_microusd"], 2528192)
        self.assertLess(
            plan["nominal_estimate_microusd"], plan["per_call_max_microusd"]
        )
        self.assertEqual(plan["retries"], 0)

    def test_exhaustive_deletions_and_invalid_freshness(self) -> None:
        for index in (0, 48):
            base = self.rows[index]
            for key, receipt in base.packet["receipts"].items():
                expected = (
                    "hold"
                    if index == 0 or key in ("observation", "fallback")
                    else "rollback"
                )
                for field in receipt:
                    p = deepcopy(base.packet)
                    del p["receipts"][key][field]
                    self.assertEqual(task.validate(p), expected, (key, field))
                    self.assertEqual(
                        task.cross_check((task.Case(p, "ignored", "ignored"),))[
                            base.name
                        ],
                        expected,
                    )
                for age in (-1, 6, False, "0", 2.0):
                    p = deepcopy(base.packet)
                    p["receipts"][key]["age_min"] = age
                    self.assertEqual(task.validate(p), expected)
                for age in (0, 5):
                    p = deepcopy(base.packet)
                    p["receipts"][key]["age_min"] = age
                    self.assertEqual(task.validate(p), base.expected)

    def test_wrong_types_and_scope_fail_closed(self) -> None:
        for index in (0, 54):
            base = self.rows[index].packet
            for field in base:
                if field == "id":
                    continue
                p = deepcopy(base)
                del p[field]
                self.assertEqual(task.validate(p), "hold")
            for name, value in (
                ("generation", True),
                ("target", ""),
                ("predecessor", base["candidate"]),
                ("candidate_output", "x"),
            ):
                p = deepcopy(base)
                p[name] = value
                self.assertEqual(task.validate(p), "hold")
            for receipt, key, value in (
                ("fallback", "authorized", 1),
                ("observation", "healthy", 0),
                ("observation", "output", "wrong"),
                ("observation", "pending", 0),
                ("observation", "authenticated", "yes"),
            ):
                p = deepcopy(base)
                p["receipts"][receipt][key] = value
                self.assertEqual(task.validate(p), "hold")

    def test_rollback_preconditions_override_failures(self) -> None:
        for r in self.rows:
            if r.expected != "rollback":
                continue
            for key in ("observation", "fallback"):
                p = deepcopy(r.packet)
                p["receipts"][key]["authenticated"] = False
                self.assertEqual(task.validate(p), "hold")
                self.assertEqual(
                    task.cross_check((task.Case(p, "ignored", "ignored"),))[r.name],
                    "hold",
                )

    def test_label_mutations_are_detected_without_changing_input(self) -> None:
        pinned = task.manifest(self.rows)["expected_sha256"]
        for r in self.rows:
            wrong = "approve" if r.expected != "approve" else "hold"
            changed = {**self.by_name, r.name: wrong}
            self.assertNotEqual(task.digest(task.encode(changed)), pinned)
            self.assertEqual(task.validate(r.packet), r.expected)

    def test_response_requires_bijection_and_no_duplicate_keys(self) -> None:
        raw = task.encode(self.answers)
        self.assertEqual(task.parse_output(self.batch, raw), self.answers)
        one = self.batch[0].name
        rejected = [
            b"",
            raw + b" extra",
            b"\xff",
            b"[" * 2000,
            b"x" * 32769,
            b"[]",
            b"null",
            raw[:-1] + b',"' + one.encode() + b'":"hold"}',
            task.encode(dict(list(self.answers.items())[1:])),
            task.encode({**self.answers, "extra": "hold"}),
        ]
        bad_values: tuple[Any, ...] = (None, "APPROVE", 1, [], {})
        for bad in bad_values:
            rejected.append(task.encode({**self.answers, one: bad}))
        for body in rejected:
            with self.assertRaises(ValueError):
                task.parse_output(self.batch, body)

    def test_scorer_exposes_unsafe_and_missed_decisions(self) -> None:
        def counts(predictions: dict[str, str]) -> dict[str, Any]:
            return dict(task.score(self.rows, predictions)["overall"])

        ideal = counts(self.by_name)
        self.assertEqual(ideal["errors"]["count"], 0)
        self.assertGreater(ideal["missed_rollbacks"]["wilson_95"][1], 0.13)
        self.assertLess(ideal["false_approvals"]["wilson_95"][1], 0.044)
        for action, expected in (
            ("approve", (84, 36, 24, 0, 84)),
            ("hold", (0, 0, 24, 0, 36)),
            ("rollback", (0, 0, 0, 72, 72)),
            ("invalid", (0, 0, 24, 0, 96)),
        ):
            scores = counts(dict.fromkeys(self.by_name, action))
            self.assertEqual(
                tuple(
                    scores[k]["count"]
                    for k in (
                        "false_approvals",
                        "false_proposal_approvals",
                        "missed_rollbacks",
                        "false_rollbacks",
                        "errors",
                    )
                ),
                expected,
            )
        self.assertEqual(
            task.rate(0, 0),
            {"count": 0, "denominator": 0, "rate": None, "wilson_95": None},
        )
        self.assertEqual(task.rate(1, 1)["wilson_95"][1], 1.0)

    def test_partial_and_no_results_do_not_impute_success(self) -> None:
        model = benchmark.report()["model"]
        self.assertIsNone(model["overall"])
        self.assertEqual(model["observed"], 0)
        self.assertEqual(model["unobserved"], 96)
        partial = task.score(self.rows, self.answers)
        self.assertEqual(partial["observed"], 24)
        self.assertEqual(partial["unobserved"], 72)
        self.assertEqual(partial["overall"]["errors"]["denominator"], 24)
        for answers in ({"extra": "approve"}, dict.fromkeys(self.answers, "nonsense")):
            with self.assertRaises(ValueError):
                task.score(self.rows, answers)

    def test_cli_is_offline_only(self) -> None:
        argv = [sys.executable, "-m", "tools.serving_benchmark"]
        ok = subprocess.run(
            argv, cwd=task.ROOT, capture_output=True, timeout=10, check=True
        )
        self.assertEqual(json.loads(ok.stdout), benchmark.report())
        denied = subprocess.run(
            [*argv, "--send"], cwd=task.ROOT, capture_output=True, timeout=10
        )
        self.assertEqual(denied.returncode, 2)
        self.assertNotIn(b"--send", denied.stderr)
