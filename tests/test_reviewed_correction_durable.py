"""Reviewed corrected gold crossing the materialized durable owner boundary."""

from __future__ import annotations

import importlib
import sqlite3
import unittest
from contextlib import closing
from dataclasses import replace
from typing import Any

from refinery import evaluation as ev
from refinery.dataset_batch import Selection, capture
from refinery.durable_dspy import Session
from refinery.lineage import digest
from refinery.materialized_use import AuthorizedBatch
from refinery.storage import VERSION, unpack


class DurableCorrectionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.h: Any = importlib.import_module(
            "test_reviewed_correction_materialization"
        ).ReviewedCorrectionTests()
        self.h.setUp()
        self.addCleanup(self.h.doCleanups)
        self.item = self.h.add()
        self.source = self.h.source
        self.selections = (Selection(self.item["item_id"], self.source),)
        manifest, _ = capture(
            self.h.registry,
            self.selections,
            purpose="optimization",
            approve=self.h.permit,
            permission_ref=self.h.ref,
        )
        self.batch = AuthorizedBatch(
            manifest, self.h.registry, self.selections, self.h.permit, self.h.ref
        )

    def session(self) -> Session:
        return Session(
            self.source.store,
            VERSION,
            "corrected-run",
            self.source.snapshot,
            provider=ev.ScriptedProvider(
                (ev.Completion(b"match:106", 1, 2, True, 1),), clock=ev.VirtualClock()
            ),
            limits=ev.Limits(8, 100, 100, 100),
            per_call=ev.Reservation(10, 10),
            budget_id="corrected-budget",
            retained_use=self.source.use,
            materialized_batches=(self.batch,),
        )

    def test_one_signed_correction_dispatch_recovery_and_withdrawal(self) -> None:
        session = self.session()
        fixture = importlib.import_module("test_durable_dspy")
        compiled = fixture.compile_fixture(session)
        self.assertEqual(compiled.status, "compiled")
        with closing(
            sqlite3.connect(f"file:{self.source.store.path}?mode=ro", uri=True)
        ) as db:
            records = db.execute(
                "SELECT request,outcome,receipt FROM attempts"
            ).fetchall()
            self.assertEqual(
                db.execute("SELECT count(*) FROM activations").fetchone(), (0,)
            )
        self.assertEqual(len(records), 1)
        request, outcome, raw = records[0]
        self.assertEqual((unpack(request).stage, outcome), ("optimization", "settled"))
        self.assertEqual(unpack(raw).content_sha256, digest(b"match:106"))
        self.assertNotEqual(unpack(raw).content_sha256, self.h.f.output.sha256)
        recovered = self.session()
        self.assertEqual(recovered.recover_compiled(), compiled)
        self.assertEqual(recovered.provider.calls, [])
        self.h.registry.withdraw(
            self.item["item_id"],
            approve=lambda d, p, r: d == self.item
            and p == "withdraw"
            and r == self.h.ref,
            permission_ref=self.h.ref,
        )
        with self.assertRaisesRegex(ValueError, "withdrawn"):
            recovered.recover_compiled()
        self.assertEqual(recovered.provider.calls, [])

    def test_counterfeit_original_or_phase_attribution_cannot_keep_correct_gold(
        self,
    ) -> None:
        session = self.session()
        batch = session.batches()[0]
        example = session.train[0]
        forged = b"other answer"
        with batch.scope() as (registry, _, selections):
            for other in (
                replace(
                    example,
                    output=replace(
                        example.output, content=forged, sha256=digest(forged)
                    ),
                ),
                replace(example, rule_id="another-rule"),
                replace(example, output=replace(example.output, revision="2")),
                replace(
                    example, source=replace(example.source, source_id="aliased-input")
                ),
            ):
                with self.assertRaisesRegex(ValueError, "not exact phase example"):
                    batch.check(
                        registry,
                        selections,
                        purpose="optimization",
                        expected_examples=(other,),
                    )
        self.assertEqual(session.provider.calls, [])
        self.assertIsNone(session.row(session.store.db))
