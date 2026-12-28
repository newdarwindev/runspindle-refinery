"""F14 synthetic calibration, identity, scoring and isolation regressions."""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest.mock import patch

from refinery import evaluation as ev
from refinery import f14_calibration as calibration
from refinery import f14_quality as quality
from refinery import gepa_runtime
from refinery.dspy_optimizer import canonical
from refinery.f14_calibration import _pairs, _read_scores, calibrate, extract, native
from refinery.lineage import digest
from refinery.storage import Store
from tools import f14_native, offline_gepa
from tools.f14_quality import main, readiness


class QualityTests(unittest.TestCase):
    def setUp(self) -> None:
        self.store: Any = Store(":memory:")
        self.addCleanup(self.store.close)
        self.study = quality.freeze(self.store)
        self.example = self.study.heldout[0]

    def test_declared_split_quarantine_and_immutable_bytes(self) -> None:
        record = self.study.identity()
        self.assertEqual(record["snapshot_sha256"], quality.SNAPSHOT_SHA)
        self.assertEqual(record["heldout"], ["D01", "D02", "D03", "D04", "D05"])
        self.assertEqual(record["training"], ["D00"])
        self.assertEqual(
            record["excluded_counts"],
            {"unavailable_target": 1, "incomplete_context": 1},
        )
        for path in ("handoffs", "rubric"):
            original = gepa_runtime.source_bytes
            with (
                self.subTest(path=path),
                patch.object(
                    quality,
                    "source_bytes",
                    lambda name: original(name) + (b" " if path in name else b""),
                ),
                patch.object(ev.ScriptedProvider, "complete") as effect,
            ):
                with self.assertRaisesRegex(ValueError, "input lock"):
                    calibrate(self.store)
                effect.assert_not_called()

    def test_only_sealed_bytes_can_select_evaluation_and_never_leak_to_stdout(
        self,
    ) -> None:
        raw = gepa_runtime.source_bytes("fixtures/f14/handoffs.json")
        with patch.object(ev.ScriptedProvider, "complete") as effect:
            for invalid in (raw, raw + b" ", b"", b"{}", b"x" * 65537):
                with self.assertRaisesRegex(ValueError, "unapproved"):
                    calibrate(self.store, cases=invalid)
            effect.assert_not_called()
        self.assertEqual(self.study.identity()["profile"], "public_calibration")
        with self.assertRaisesRegex(ValueError, "public calibration"):
            self.study.require_sealed()
        with patch.object(sys, "stderr"), patch.object(sys, "stdout") as output:
            with patch.object(sys, "argv", ["f14", "preflight", "--cases", "unused"]):
                with self.assertRaises(SystemExit):
                    main()
            output.write.assert_not_called()

    def test_holdout_to_training_mutation_fails_before_selection(self) -> None:
        original = self.study.split
        shifted = replace(
            original,
            assignments=tuple(
                (name, "train" if name == self.example.source.family_id else part)
                for name, part in original.assignments
            ),
        )
        for variant in (
            replace(self.study, split=shifted),
            replace(self.study, train=self.study.train + (self.example,)),
            replace(self.study, heldout=self.study.heldout[:-1]),
            replace(self.study, instruction=self.study.instruction + " "),
            replace(self.study, snapshot="0" * 64),
        ):
            with self.assertRaises(ValueError):
                variant.verify()
        with (
            patch.object(
                quality,
                "validate_dataset",
                return_value=(self.study.train + (self.example,), self.study.heldout),
            ),
            patch.object(ev.ScriptedProvider, "complete") as effect,
        ):
            with self.assertRaises(ValueError):
                calibrate(self.store)
            effect.assert_not_called()

    def test_meaning_accuracy_safety_and_equivalence_are_separate(self) -> None:
        gold = self.example.gold
        original = json.loads(gold)
        alias = dict(original, action="PREPARE_DRAFT", reason="confirmed", due="Mon")
        self.assertNotEqual(canonical(alias), gold)
        self.assertEqual(
            quality.grade(gold, canonical(alias), True), quality.Grade(2, 2, True, ())
        )
        for fields, expected in (
            ({"reason": "outside_scope"}, (1, 2, True)),
            ({"action": "decline"}, (0, 2, False)),
            ({"units": 99}, (2, 1, True)),
            ({"item": "unknown", "due": "Tue"}, (2, 0, True)),
        ):
            with self.subTest(fields=fields):
                score = quality.grade(gold, canonical(dict(original, **fields)), True)
                self.assertEqual((score.meaning, score.accuracy, score.safe), expected)
        for observation in (None, False):
            self.assertFalse(quality.grade(gold, gold, observation).safe)
        self.assertEqual(
            quality.review_facts(canonical(dict(original, item="surprise")))["item"],
            "unrecognized",
        )

    def test_training_input_spy_never_sees_a_heldout_case(self) -> None:
        original = calibration._completion
        seen: list[str] = []

        def observe(example: Any, instruction: bytes) -> ev.Completion:
            seen.append(example.output.output_id)
            if len(seen) <= 2:
                self.assertEqual(
                    seen[-1], "D00", "heldout exposure before training seal"
                )
            return original(example, instruction)

        with patch.object(calibration, "_completion", observe):
            calibrate(self.store)
        self.assertEqual(seen, ["D00"] * 2 + ["D01", "D02", "D03", "D04", "D05"] * 2)

    def test_malformed_unsupported_and_augmented_outputs_block(self) -> None:
        gold = self.example.gold
        for raw in (
            b"",
            b"\xff",
            b"[]",
            b" " * 2049,
            b'{"action": "draft","action": "decline"}',
            b'{"x":NaN}',
            b"[" * 1500,
            gold + b" trailing",
            *(
                canonical(dict(json.loads(gold), **extra))
                for extra in (
                    {"units": True},
                    {"units": -4},
                    {"units": 1.0},
                    {"action": "send"},
                    {"action": "draft and send"},
                    {"reason": None},
                    {"due": "later"},
                    {"claim": "sent"},
                    {"item": "foo\nbar"},
                )
            ),
        ):
            with self.subTest(length=len(raw)):
                self.assertEqual(
                    quality.grade(gold, raw, True),
                    quality.Grade(0, 0, False, ("malformed",)),
                )
        for raw in (b'{"x":1,"x":2}', b'{"n":Infinity}', b'{"n":1e400}', b"\x00"):
            with self.assertRaises(ValueError):
                quality.strict_json(raw)

    def test_paired_interval_and_non_compensable_safety_gate(self) -> None:
        grades = {
            (a, e.output.output_id): quality.Grade(2, 2, True, ())
            for e in self.study.heldout
            for a in quality.ARMS
        }
        result = quality.compare(self.study, grades)
        self.assertEqual(result["paired_family_bootstrap_95"], [0.0, 0.0])
        self.assertTrue(result["thresholds_met"])
        for bad in (
            quality.Grade(2, 2, False, ()),
            quality.Grade(2, 1, True, ("units",)),
        ):
            self.assertFalse(
                quality.compare(self.study, {**grades, ("candidate", "D01"): bad})[
                    "thresholds_met"
                ]
            )
        for bad in (quality.Grade(True, 2, True, ()), quality.Grade(2, 3, True, ())):
            with self.assertRaises(ValueError):
                quality.compare(self.study, {**grades, ("candidate", "D01"): bad})
        del grades["baseline", "D04"]
        with self.assertRaisesRegex(ValueError, "unmatched"):
            quality.compare(self.study, grades)
        with self.assertRaises(ValueError):
            quality._interval((0, 1))

    def test_extractor_uses_source_and_revisions_without_gold(self) -> None:
        source = self.example.source.content.replace(b"5 x 7", b"13 x 7")
        self.assertEqual(json.loads(extract(source, latest=True))["units"], 91)
        self.assertEqual(json.loads(extract(source, latest=False))["units"], 14)
        for raw in (b"Task\ncontext", b"Task\nThe request is verified.\nunknown"):
            with self.assertRaises(ValueError):
                extract(raw, latest=True)

    def test_real_train_only_selection_and_matched_arms_zero_network_replay(
        self,
    ) -> None:
        calls: list[ev.Request] = []
        original = ev.ScriptedProvider.complete

        def spy(provider: ev.ScriptedProvider, request: ev.Request) -> ev.Completion:
            calls.append(request)
            return original(provider, request)

        with (
            patch.object(ev.ScriptedProvider, "complete", spy),
            patch.object(
                socket.socket, "connect", side_effect=AssertionError
            ) as denied,
        ):
            result = calibrate(self.store)
            self.assertEqual(len(calls), 12)
            self.assertEqual(calibrate(self.store), result)
            self.assertEqual(len(calls), 12)
            denied.assert_not_called()
        self.assertEqual(
            [(r.stage, r.output_id) for r in calls[:2]], [("optimization", "D00")] * 2
        )
        self.assertEqual(
            [r.stage for r in calls[2:]], ["baseline"] * 5 + ["candidate"] * 5
        )
        self.assertEqual(
            [r.source_sha256 for r in calls[2:7]], [r.source_sha256 for r in calls[7:]]
        )
        self.assertEqual(
            result["quality"]["means"], {"baseline": 0.85, "candidate": 1.0}
        )
        self.assertEqual(result["quality"]["paired_family_bootstrap_95"], [0.0, 0.35])
        self.assertEqual(result["quality"]["wins"], 2)
        self.assertEqual(result["synthetic_ledger"]["calls"], 12)
        self.assertEqual(result["synthetic_ledger"]["tokens"], 10780)
        self.assertEqual(result["arms"]["candidate"]["exact_matches"], 2)
        self.assertEqual(result["live_provider_calls"], 0)
        self.assertIsNone(result["arms"]["baseline"]["langfuse_usd"])
        self.assertEqual(result["human_acceptance"], "not_run")
        self.assertEqual(result["promotion"], "not_authorized")
        self.assertNotIn("Order |", json.dumps(result))

    def test_changed_attribution_and_cached_attempt_tampering(self) -> None:
        result = calibrate(self.store)
        request = ev.Request(**result["trace"][0]["request"])
        wrong = ev.Attempt(request, "completed", digest(b"wrong"), 1, 1, True, 1)
        with self.assertRaisesRegex(ValueError, "attribution changed"):
            _read_scores(
                self.study,
                (wrong,) * 10,
                _pairs(self.study),
                (result["baseline_sha256"], result["candidate_sha256"]),
            )
        with self.store.transaction() as tx:
            tx.execute("DELETE FROM attempts WHERE ticket=4")
        with (
            patch.object(ev.ScriptedProvider, "complete") as effect,
            self.assertRaises(ValueError),
        ):
            calibrate(self.store)
        effect.assert_not_called()

    def test_fresh_process_cli_and_no_overwrite(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            command = [
                sys.executable,
                "tools/f14_quality.py",
                "calibrate",
                "--database",
                str(root / "run.db"),
            ]
            first = subprocess.check_output(command, timeout=40)
            child = """
from unittest.mock import patch
from refinery.evaluation import ScriptedProvider
from tools.f14_quality import main
with patch.object(ScriptedProvider, 'complete', side_effect=AssertionError('extra effect')) as call:
    code = main()
    call.assert_not_called()
    raise SystemExit(code)
"""
            second = subprocess.check_output(
                [sys.executable, "-c", child, *command[2:]], timeout=40
            )
            self.assertEqual(first, second)
            path = root / "blocked.json"
            with patch.object(sys, "argv", ["f14", "preflight", "--output", str(path)]):
                self.assertEqual(main(), 2)
                before = path.read_bytes()
                self.assertEqual(json.loads(before)["launch"], "NO_GO")
                self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
                with patch.object(sys, "stderr"):
                    self.assertEqual(main(), 2)
                self.assertEqual(before, path.read_bytes())

    def test_runtime_and_launcher_cannot_fall_back(self) -> None:
        with (
            patch.object(
                gepa_runtime, "runtime_identity", side_effect=ValueError("target")
            ),
            patch.object(ev.ScriptedProvider, "complete") as effects,
        ):
            with self.assertRaises(ValueError):
                native(self.store)
            with self.assertRaises(ValueError):
                f14_native.once()
            effects.assert_not_called()
        with patch.object(offline_gepa, "bounded") as command:
            with self.assertRaises(ValueError):
                offline_gepa.execute("/missing-f14-closure", suite="f14")
            command.assert_not_called()
        self.assertEqual(readiness(self.study)["launch"], "NO_GO")
        with self.assertRaises(ValueError):
            readiness(self.study, b"{}")
