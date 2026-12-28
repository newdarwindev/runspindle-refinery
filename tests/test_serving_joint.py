"""Exercise the joint lane's local witness without requiring a Core checkout."""

from __future__ import annotations

import sqlite3
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from refinery.serving import LocalServing
from tools import serving_joint as joint


class JointWitnessTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name)
        self.adapter = LocalServing(self.path / "serving.sqlite")
        self.addCleanup(self.adapter.close)
        self.old = joint.candidate(0)
        self.new = joint.candidate(1)
        self.assertTrue(
            self.adapter.load(
                "install", "local", 1, joint.digest(self.old), self.old, None
            )
        )

    def test_failed_write_rolls_back_load_and_does_not_poison_the_loader(self) -> None:
        before = joint.observed(self.path, 0, self.adapter)
        effect = joint.FailedReplacement(self.adapter)
        actual = self.adapter.readback("local")
        self.assertIs(
            effect.load(
                "replace", "local", 2, joint.digest(self.new), self.new, actual
            ),
            False,
        )
        self.assertEqual(effect.denied, 1)
        self.assertEqual(joint.observed(self.path, 0, self.adapter), before)
        self.assertTrue(
            self.adapter.load(
                "replace", "local", 2, joint.digest(self.new), self.new, actual
            )
        )
        self.assertEqual(joint.observed(self.path, 1, self.adapter)["output"], "jade")

    def test_uncertain_load_is_never_turned_into_pre_effect_rejection(self) -> None:
        effect = joint.FailedReplacement(self.adapter)
        with (
            patch.object(
                self.adapter,
                "load",
                side_effect=sqlite3.OperationalError("unconfirmed"),
            ),
            self.assertRaises(sqlite3.OperationalError),
        ):
            effect.load()
        self.assertEqual(effect.denied, 0)
        with self.assertRaises(ValueError):
            effect.load(
                "replace",
                "local",
                2,
                joint.digest(self.old),
                self.new,
                self.adapter.readback("local"),
            )
        self.assertEqual(effect.denied, 0)

    def test_witness_rejects_wrong_output_or_digest_even_with_right_row(self) -> None:
        good = self.adapter.predict("local", "hello")
        for receipt in (
            {**good, "output": "jade"},
            {**good, "candidate_sha256": joint.digest(self.new)},
            {**good, "extra": "ambiguous"},
        ):
            with (
                patch.object(self.adapter, "predict", return_value=receipt),
                self.assertRaises(ValueError),
            ):
                joint.observed(self.path, 0, self.adapter)

    def test_witness_rejects_false_attribution_and_extra_committed_loads(self) -> None:
        prior = self.adapter.readback("local")
        with (
            patch.object(
                self.adapter,
                "predict",
                return_value={
                    "output": "jade",
                    "candidate_sha256": joint.digest(self.new),
                },
            ),
            self.assertRaises(ValueError),
        ):
            joint.observed(self.path, 1, self.adapter)
        self.assertTrue(
            self.adapter.load(
                "install", "local", 1, joint.digest(self.old), self.old, prior
            )
        )
        with self.assertRaises(ValueError):
            joint.observed(self.path, 0, self.adapter)

    def test_same_bytes_at_different_generation_do_not_restore_history(self) -> None:
        self.adapter.db.execute("UPDATE active SET generation=3,activation='restore'")
        with self.assertRaises(ValueError):
            joint.observed(self.path, 0, self.adapter)
        with self.assertRaises(ValueError):
            joint.observed(self.path, 2, self.adapter)

    def test_unpinned_dirty_or_drifted_core_is_rejected_before_build(self) -> None:
        target = self.path / "target"
        (self.path / "Cargo.lock").write_bytes(b"locked")
        for returns in (
            [b"0" * 40],
            [joint.CORE.encode(), b"changed"],
            [joint.CORE.encode(), b"", b"other"],
        ):
            with (
                patch.object(joint, "command", side_effect=returns),
                self.assertRaises(ValueError),
            ):
                joint.compile_fixture(self.path, target)
        self.assertFalse(target.exists())

    def test_runner_failure_cannot_masquerade_as_a_core_denial(self) -> None:
        failed = subprocess.CompletedProcess(["fixture"], 78, b"", b"runtime failure")
        with (
            patch.object(subprocess, "run", return_value=failed),
            self.assertRaises(subprocess.CalledProcessError),
        ):
            joint.call(self.path, "verify", {})
        denied = subprocess.CompletedProcess(
            ["fixture"], 78, b"", b"fixture authority denied\n"
        )
        with patch.object(subprocess, "run", return_value=denied):
            self.assertIsNone(joint.call(self.path, "verify", {}))

    def test_offline_audit_boundary(self) -> None:
        for name in ("socket.__new__", "socket.getaddrinfo", "socket.connect"):
            with self.assertRaises(RuntimeError):
                joint.no_network(name, ())
