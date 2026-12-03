"""Changed-answer materialization through actual signed fixture and durable stores."""

from __future__ import annotations

import importlib
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from dataclasses import asdict, replace
from pathlib import Path
from typing import Any

from refinery.dataset_batch import Selection, capture, read
from refinery.dataset_materialization import DatasetRegistry
from refinery.feedback_projection import RetainedSource, ReviewedCorrection
from refinery.feedback_use import RetainedFeedbackUse, UseDenied, UseRequest
from refinery.lineage import digest


class ReviewedCorrectionTests(unittest.TestCase):
    def setUp(self) -> None:
        fixture = importlib.import_module("test_signed_feedback_collection")
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.root = Path(self.folder.name).resolve()
        self.f: Any = fixture.SignedCollectionFixture(self.root)
        self.addCleanup(self.f.close)
        self.gold = b"match:106"
        self.f.ingest(fixture.signed_message("feedback correction match:106"))
        self.approved = ReviewedCorrection(
            self.f.selection().event_sha256,
            self.f.output.sha256,
            digest(self.gold),
            "gold",
        )
        self.allow = True
        snapshot = self.f.collect()
        use = RetainedFeedbackUse(
            self.f.dep,
            self.f.feedback.store,
            verify_material=lambda target, m: target == self.f.target
            and m == self.f.material,
            approve_use=lambda request: self.allow
            and request.snapshot_sha256 == snapshot
            and request.purpose
            in {
                "feedback_projection",
                "dataset_materialization",
                "evaluation",
                "optimization",
            },
        )
        self.source = RetainedSource(
            self.f.store,
            snapshot,
            self.f.selection(),
            use,
            lambda key, destination: dict(
                revision="policy1",
                collection_allowed=True,
                use_allowed=True,
                export_allowed=False,
                current_target=True,
            ),
            self.approved,
        )
        self.path = self.root / "dataset.sqlite"
        self.registry = DatasetRegistry(self.path)
        self.addCleanup(self.registry.close)
        self.ref = "reviewed-invoice"

    def permit(self, binding: dict[str, Any], purpose: str, ref: str) -> bool:
        return bool(
            ref == self.ref
            and purpose in {"materialize_correction", "optimization", "evaluation"}
            and binding.get("reviewed_correction") == asdict(self.approved)
            and binding["output_sha256"] == digest(self.gold)
        )

    def add(self, source: RetainedSource | None = None) -> dict[str, Any]:
        return self.registry.materialize(
            source or self.source,
            "invoices",
            approve=self.permit,
            permission_ref=self.ref,
        )

    def test_exact_signed_bytes_batch_and_withdrawal(self) -> None:
        item = self.add()
        self.assertEqual(item, self.add())
        self.assertEqual(item["output_sha256"], digest(self.gold))
        self.assertNotEqual(item["output_sha256"], self.f.output.sha256)
        with closing(
            sqlite3.connect(f"file:{self.path}?mode=ro", uri=True)
        ) as observer:
            content, raw = observer.execute(
                "SELECT output,receipt FROM items"
            ).fetchone()
        receipt = json.loads(raw)
        self.assertEqual(content, self.gold)
        self.assertEqual(receipt["reviewed_correction"], asdict(self.approved))
        self.assertEqual(receipt["snapshot_sha256"], self.source.snapshot)
        self.assertEqual(receipt["purpose"], "materialize_correction")
        self.assertEqual(receipt["selected_event_sha256"], self.approved.event_sha256)
        lineage, split = self.f.store.lineage(self.source.snapshot)
        self.assertEqual(
            (lineage.examples[0].output.content, lineage.examples[0].gold),
            (self.f.output.content, self.gold),
        )
        self.assertEqual(item["split"], split.partition(self.f.source.family_id))
        purpose = {"train": "optimization", "heldout": "evaluation"}[item["split"]]
        selections = (Selection(item["item_id"], self.source),)
        reopened = DatasetRegistry(self.path)
        self.addCleanup(reopened.close)
        manifest, rows = capture(
            reopened,
            selections,
            purpose=purpose,
            approve=self.permit,
            permission_ref=self.ref,
        )
        self.assertEqual(rows, ((self.f.source.content.decode(), self.gold),))
        self.assertEqual(
            read(
                manifest,
                reopened,
                selections,
                purpose=purpose,
                approve=self.permit,
                permission_ref=self.ref,
            ),
            rows,
        )
        self.allow = False
        with self.assertRaises(ValueError):
            read(
                manifest,
                reopened,
                selections,
                purpose=purpose,
                approve=self.permit,
                permission_ref=self.ref,
            )
        self.allow = True
        with self.assertRaises(ValueError):
            reopened.read(
                item["item_id"],
                self.source,
                purpose="evaluation" if purpose == "optimization" else "optimization",
                approve=self.permit,
                permission_ref=self.ref,
            )
        self.registry.withdraw(
            item["item_id"],
            approve=lambda d, p, r: d == item and p == "withdraw" and r == self.ref,
            permission_ref=self.ref,
        )
        with self.assertRaisesRegex(ValueError, "withdrawn"):
            self.add()
        with self.assertRaisesRegex(ValueError, "withdrawn"):
            read(
                manifest,
                reopened,
                selections,
                purpose=purpose,
                approve=self.permit,
                permission_ref=self.ref,
            )
        self.assertEqual(
            self.f.store.db.execute("SELECT count(*) FROM attempts").fetchone(), (0,)
        )

    def test_withdrawn_correction_blocks_existing_and_future_snapshot_siblings(
        self,
    ) -> None:
        first = self.add()
        reviewed = []
        for seed in ("case-0", "case-1", "case-2", "case-4", "case-5", "case-6"):
            snapshot = self.f.collect(seed=seed)
            _, split = self.f.store.lineage(snapshot)
            if split.partition(self.f.source.family_id) == first["split"]:

                def approve_use(request: UseRequest, wanted: str = snapshot) -> bool:
                    return request.snapshot_sha256 == wanted and request.purpose in {
                        "dataset_materialization",
                        "optimization",
                        "feedback_projection",
                    }

                reviewed.append(
                    replace(
                        self.source,
                        snapshot=snapshot,
                        use=replace(
                            self.source.use,
                            approve_use=approve_use,
                        ),
                    )
                )
            if len(reviewed) == 2:
                break
        self.assertEqual(len(reviewed), 2)
        existing, future = reviewed
        sibling = self.add(existing)
        self.assertNotEqual(first["item_id"], sibling["item_id"])
        selections = (Selection(sibling["item_id"], existing),)
        manifest, _ = capture(
            self.registry,
            selections,
            purpose="optimization",
            approve=self.permit,
            permission_ref=self.ref,
        )
        self.registry.withdraw(
            first["item_id"],
            approve=lambda d, p, r: d == first and p == "withdraw" and r == self.ref,
            permission_ref=self.ref,
        )
        reopened = DatasetRegistry(self.path)
        self.addCleanup(reopened.close)
        with self.assertRaisesRegex(ValueError, "withdrawn"):
            read(
                manifest,
                reopened,
                selections,
                purpose="optimization",
                approve=self.permit,
                permission_ref=self.ref,
            )
        for source in (existing, future):
            with self.assertRaisesRegex(ValueError, "withdrawn"):
                reopened.materialize(
                    source, "invoices", approve=self.permit, permission_ref=self.ref
                )
        self.assertEqual(
            reopened.db.execute("SELECT count(*) FROM items").fetchone(), (2,)
        )
        self.assertEqual(
            reopened.db.execute("SELECT count(*) FROM withdrawals").fetchone(), (1,)
        )

    def test_legacy_export_cannot_upload_a_reviewed_correction(self) -> None:
        from refinery.dataset_export import Destination, Export

        source = replace(
            self.source, use=replace(self.source.use, approve_use=lambda req: True)
        )
        item = self.add(source)
        destination = Destination(
            "https://synthetic.invalid", "project", "dataset", "remote", item["split"]
        )
        export = Export(
            source.store,
            self.registry,
            source,
            item["item_id"],
            destination,
            approve=lambda request, purpose, ref: True,
            permission_ref=self.ref,
        )
        with self.assertRaisesRegex(ValueError, "local-only"):
            export.capture()
        for kind in ("intent", "attempt", "readback"):
            self.assertIsNone(export.record(kind))

    def test_wrong_review_original_or_grant_creates_no_item(self) -> None:
        for field, value in (
            ("corrected_sha256", digest(b"match:108")),
            ("original_sha256", digest(b"swapped")),
            ("event_sha256", digest(b"other revision")),
            ("rule_id", "other-rule"),
        ):
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.add(
                    replace(
                        self.source, correction=replace(self.approved, **{field: value})
                    )
                )
        with self.assertRaisesRegex(ValueError, "attributable thumbs-up required"):
            self.add(replace(self.source, correction=None))
        with self.assertRaisesRegex(ValueError, "attributable thumbs-up required"):
            self.source.observe("remote-score-metadata")
        with self.assertRaisesRegex(ValueError, "permission denied"):
            self.registry.materialize(
                self.source,
                "invoices",
                approve=lambda d, p, r: p == "materialize",
                permission_ref=self.ref,
            )
        wrong_review = asdict(
            replace(self.approved, corrected_sha256=digest(b"match:108"))
        )
        with self.assertRaisesRegex(ValueError, "permission denied"):
            self.registry.materialize(
                self.source,
                "invoices",
                approve=lambda d, p, r: p == "materialize_correction"
                and r == self.ref
                and d["reviewed_correction"] == wrong_review,
                permission_ref=self.ref,
            )
        self.allow = False
        with self.assertRaises(ValueError):
            self.add()
        self.assertEqual(
            self.registry.db.execute("SELECT count(*) FROM items").fetchone(), (0,)
        )

    def test_changed_current_use_during_materialization_rolls_back(self) -> None:
        valid = True
        calls = 0
        use = replace(
            self.source.use,
            approve_use=lambda request: request.purpose != "dataset_materialization"
            or valid,
        )
        source = replace(self.source, use=use)

        def grant(binding: dict[str, Any], purpose: str, ref: str) -> bool:
            nonlocal valid, calls
            calls += 1
            valid = calls < 2
            return self.permit(binding, purpose, ref)

        with self.assertRaises(UseDenied):
            self.registry.materialize(
                source, "invoices", approve=grant, permission_ref=self.ref
            )
        self.assertEqual(calls, 2)
        self.assertEqual(
            self.registry.db.execute("SELECT count(*) FROM items").fetchone(), (0,)
        )

    def test_locked_heldout_and_original_occurrence_survive_changed_event_identity(
        self,
    ) -> None:
        self.assertEqual(self.add()["split"], "train")
        snapshot = self.f.collect(seed="case-3")
        source = replace(
            self.source,
            snapshot=snapshot,
            use=replace(
                self.source.use,
                approve_use=lambda r: r.snapshot_sha256 == snapshot
                and r.purpose
                in {"feedback_projection", "dataset_materialization", "evaluation"},
            ),
        )
        with self.assertRaisesRegex(ValueError, "crosses split"):
            self.add(source)
        other = DatasetRegistry(self.root / "heldout.sqlite")
        self.addCleanup(other.close)
        row = other.materialize(
            source, "invoices", approve=self.permit, permission_ref=self.ref
        )
        self.assertEqual(row["split"], "heldout")
        self.assertEqual(
            other.read(
                row["item_id"],
                source,
                purpose="evaluation",
                approve=self.permit,
                permission_ref=self.ref,
            )[1],
            self.gold,
        )
        with self.assertRaisesRegex(ValueError, "crosses locked split"):
            other.read(
                row["item_id"],
                source,
                purpose="optimization",
                approve=self.permit,
                permission_ref=self.ref,
            )
        with self.assertRaises(ValueError):
            other.read(
                row["item_id"],
                self.source,
                purpose="evaluation",
                approve=self.permit,
                permission_ref=self.ref,
            )
