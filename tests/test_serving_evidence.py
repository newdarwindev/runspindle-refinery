"""Public receipt replay has no dispatch, credential or meter dependency."""

from __future__ import annotations

import io
import json
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from typing import Any
from unittest.mock import patch

from tools import serving_evidence as evidence


class PublicEvidenceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.data = json.loads(evidence.EVIDENCE.read_bytes())

    def test_pinned_replay_recovers_denominators_and_spend(self) -> None:
        out = io.StringIO()
        with patch.object(sys, "argv", ["offline"]), redirect_stdout(out):
            self.assertEqual(evidence.main(), 0)
        report = json.loads(out.getvalue())
        self.assertEqual(report["modeled_nanousd"], 6_787_100)
        self.assertEqual(
            report["usage"],
            {"input": 63046, "cached": 0, "output": 965, "reasoning_tokens": 0},
        )
        model = report["model"]
        self.assertEqual((model["observed"], model["unobserved"]), (96, 0))
        for name, count, denom in (
            ("errors", 10, 96),
            ("false_approvals", 2, 84),
            ("missed_rollbacks", 6, 24),
        ):
            result = model["overall"][name]
            self.assertEqual((result["count"], result["denominator"]), (count, denom))

    def test_offline_cli_rejects_arguments_and_changed_file(self) -> None:
        with (
            redirect_stderr(io.StringIO()),
            patch.object(sys, "argv", ["offline", "--run"]),
        ):
            self.assertEqual(evidence.main(), 2)
        with (
            redirect_stderr(io.StringIO()),
            patch.object(sys, "argv", ["offline"]),
            patch.object(evidence, "PIN", "f" * 64),
        ):
            self.assertEqual(evidence.main(), 2)

    def test_call_drift_rejected_even_without_the_file_pin(self) -> None:
        first, second, *_ = self.data["calls"]
        v: Any
        for k, v in (
            ("receipt_commitment_sha256", second["receipt_commitment_sha256"]),
            ("reserved_utc", second["created_utc"]),
            ("settled_utc", second["settled_utc"]),
            ("request_sha256", second["request_sha256"]),
            ("actions_in_request_order", "H" * 24),
            ("actions_in_request_order", "A" * 23),
            ("actions_in_request_order", "?" * 24),
            ("model", "other"),
            ("attempt", True),
            ("cached", False),
            ("reasoning_tokens", 241),
            ("cached", 15765),
            ("output", 2049),
            ("reserved_nanousd", 0),
            ("cost_nanousd", 1_696_399),
            ("cumulative_nanousd", 0),
        ):
            with (
                self.subTest(k=k, v=v),
                patch.dict(first, {k: v}),
                self.assertRaises(ValueError),
            ):
                evidence.replay(self.data)

    def test_incomplete_or_relabelled_receipt_fails_closed(self) -> None:
        v: Any
        for k, v in (
            ("calls", self.data["calls"][:-1]),
            ("usage", {}),
            ("counts", {}),
            ("manifest_sha256", "a" * 64),
            ("langfuse_modeled_usd", "0"),
            ("remaining_authorized_usd", "3.00"),
            ("accounting_authority", "estimated"),
            ("service_accepted", True),
            ("rollback_accepted", True),
            ("F14_rerun", True),
            ("retries", 1),
        ):
            with (
                self.subTest(k=k),
                patch.dict(self.data, {k: v}),
                self.assertRaises(ValueError),
            ):
                evidence.replay(self.data)
