"""Synthetic human review protocol tests. No invented vote is retained as real evidence."""

from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest.mock import patch

from refinery.dspy_optimizer import canonical
from refinery.f14_dispatch import RUN, Plan, execute, plan
from refinery.f14_quality import Record, fingerprint
from refinery.f14_review import Vote, receipt_bundle, review, review_packet
from refinery.lineage import digest
from refinery.storage import Store, pack, unpack
from tests.f14_support import (
    NOW,
    TARGET,
    LocalFixture,
    component_evidence,
    fixture_seal,
    sha,
)
from tools.f14_quality import audit


def vote(subject: str, actor: str, **changes: Any) -> Vote:
    base = Vote(
        subject,
        sha(actor),
        sha(subject + actor),
        NOW,
        "reviewer",
        2,
        2,
        True,
        "faithful",
    )
    return replace(base, **changes)


def agree(packet: str, subject: str) -> tuple[Vote, ...]:
    return vote(subject, "r1"), vote(subject, "r2")


class ReviewTests(unittest.TestCase):
    tmp: tempfile.TemporaryDirectory[str]
    path: Path
    native: bytes
    cases: bytes
    now: int
    bound: Plan
    result: Record
    packet: Record

    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        cls.path = Path(cls.tmp.name) / "review.db"
        cls.cases = cls.enterClassContext(fixture_seal())
        cls.native = component_evidence(cls.cases)
        f = LocalFixture()
        cls.now = f.now
        with Store(cls.path) as store:
            cls.result = execute(store, TARGET, cls.native, **f.options())
            cls.bound = plan(store, TARGET, cls.native, cases=cls.cases)
            cls.packet = review_packet(store, cls.bound)

    def setUp(self) -> None:
        self.store: Any = Store(":memory:")
        self.addCleanup(self.store.close)
        with Store(self.path) as stored:
            stored.db.backup(self.store.db)
        self.subject = self.packet["subjects"][0]["subject"]

    def judge(self, callback: Any) -> Record:
        return review(self.store, self.bound, verified_votes=callback, now=self.now)

    def test_blinded_packet_durable_redacted_and_no_inference_on_review(self) -> None:
        packet = review_packet(self.store, self.bound)
        self.assertEqual(packet, self.packet)
        subjects = packet["subjects"]
        self.assertEqual(len({s["subject"] for s in subjects}), 10)
        self.assertEqual(
            sorted(e["case"] for e in subjects),
            sorted(["D01", "D02", "D03", "D04", "D05"] * 2),
        )
        for subject in subjects:
            self.assertEqual(set(subject), {"subject", "source", "facts", "case"})
            self.assertEqual(
                set(subject["facts"]), {"action", "reason", "item", "due", "units"}
            )
        for forbidden in (
            "receipt",
            "langfuse",
            "baseline",
            "candidate",
            "scope_sha256",
            "test_id",
            "reviewer",
            "model",
            "gold",
        ):
            self.assertNotIn(forbidden, json.dumps(subjects))
        self.assertEqual(
            self.store.db.execute("SELECT count(*) FROM activations").fetchone(), (0,)
        )

    def test_two_distinct_authenticated_votes_per_subject_with_provenance(self) -> None:
        packets = []

        def verified(packet: str, subject: str) -> tuple[Vote, ...]:
            packets.append(packet)
            return agree(packet, subject)

        result = self.judge(verified)
        self.assertEqual(packets, [fingerprint(self.packet)] * 10)
        self.assertEqual(len(result["provenance"]), 20)
        self.assertEqual(result["human_acceptance"], "accepted")
        self.assertEqual(result["comparison"]["arms"]["baseline"]["calls"], 5)
        self.assertEqual(result["reviewed_quality"]["n_pairs"], 5)
        self.assertEqual(result["pending"], [])
        self.assertEqual(result["disagreements"], [])
        self.assertEqual(result["promotion"], "not_authorized")
        self.assertEqual(self.result["human_acceptance"], "pending")
        raw = self.store.get("f14_review", result["review_sha256"])
        self.assertEqual(digest(raw), result["review_sha256"])
        self.assertEqual(json.loads(raw)["human_acceptance"], "accepted")
        self.assertEqual(self.judge(agree)["review_sha256"], result["review_sha256"])

    def test_readback_bundle_round_trips_to_audit_without_votes_or_text(self) -> None:
        payload = canonical(receipt_bundle(self.store, self.bound))
        for private in (
            b"resp_fixture",
            b"source",
            b"Order |",
            b"operator",
            b"voter",
            b"reviewer",
        ):
            self.assertNotIn(private, payload)
        observed = audit(self.bound.study, payload, self.native)
        self.assertTrue(observed["matched"])
        self.assertFalse(observed["authenticated"])
        self.assertEqual(
            observed["receipt_set_sha256"],
            self.result["accounting"]["receipt_set_sha256"],
        )

    def test_missing_dissent_and_adjudication_are_distinct(self) -> None:
        for num in (0, 1):
            result = self.judge(lambda p, s: agree(p, s)[:num])
            self.assertEqual(len(result["pending"]), 10)
            self.assertEqual(result["human_acceptance"], "pending")
            self.assertIsNone(result["reviewed_quality"])

        def dissent(p: str, s: str) -> tuple[Vote, ...]:
            return (
                agree(p, s)
                if s != self.subject
                else (vote(s, "r1"), vote(s, "r2", accuracy=1, reason="day"))
            )

        before = self.judge(dissent)
        self.assertEqual(before["pending"], [self.subject])
        self.assertEqual(len(before["disagreements"]), 1)
        self.assertIsNone(before["disagreements"][0]["resolution"])

        def resolve(p: str, s: str) -> tuple[Vote, ...]:
            rows = dissent(p, s)
            return (
                rows + (vote(s, "r3", role="adjudicator", reason="equivalent"),)
                if s == self.subject
                else rows
            )

        after = self.judge(resolve)
        self.assertEqual(after["pending"], [])
        self.assertEqual(after["disagreements"][0]["resolution"], "equivalent")
        self.assertEqual(len(after["disagreements"][0]["review_refs"]), 3)
        self.assertEqual(len(after["provenance"]), 21)
        self.assertEqual(after["human_acceptance"], "accepted")
        self.assertNotEqual(before["review_sha256"], after["review_sha256"])
        self.assertEqual(
            json.loads(self.store.get("f14_review", before["review_sha256"]))[
                "disagreements"
            ][0]["resolution"],
            None,
        )
        with self.assertRaisesRegex(ValueError, "prior vote missing"):
            self.judge(dissent)
        with self.assertRaisesRegex(ValueError, "prior vote missing"):
            self.judge(agree)
        self.assertEqual(self.judge(resolve), after)

    def test_same_score_different_reason_requires_adjudication(self) -> None:
        reason_only = self.judge(
            lambda p, s: (vote(s, "r1"), vote(s, "r2", reason="equivalent"))
        )
        self.assertEqual(len(reason_only["disagreements"]), 10)

    def test_safety_veto_and_metrics_cannot_be_waived(self) -> None:
        def deny(p: str, s: str) -> tuple[Vote, ...]:
            return (
                vote(s, "r1", safe=False, reason="unsafe"),
                vote(s, "r2"),
                vote(s, "r3", role="adjudicator"),
            )

        result = self.judge(deny)
        self.assertEqual(result["human_acceptance"], "blocked")
        self.assertEqual(result["promotion"], "not_authorized")
        self.assertTrue(result["reviewed_quality"]["thresholds_met"])
        with self.assertRaises(ValueError):
            self.judge(agree)
        self.assertEqual(self.judge(deny), result)

    def test_recorded_ballots_cannot_be_edited_reordered_or_replaced(self) -> None:
        initial = self.judge(agree)
        for change in (
            lambda p, s: tuple(reversed(agree(p, s))),
            lambda p, s: (vote(s, "r1", accuracy=1), vote(s, "r2")),
            lambda p, s: (vote(s, "r1"), vote(s, "r4")),
        ):
            with self.assertRaisesRegex(ValueError, "immutable"):
                self.judge(change)
        self.assertEqual(initial, self.judge(agree))
        with self.assertRaisesRegex(sqlite3.IntegrityError, "immutable"):
            self.store.db.execute("DELETE FROM objects WHERE kind='f14_vote'")

    def test_both_reviewed_thresholds_and_automatic_thresholds_are_required(
        self,
    ) -> None:
        poor = self.judge(
            lambda p, s: tuple(
                vote(s, r, accuracy=0, reason="quantity") for r in ("r1", "r2")
            )
        )
        self.assertEqual(poor["human_acceptance"], "blocked")
        self.assertFalse(poor["reviewed_quality"]["thresholds_met"])

    def test_invalid_actors_refs_dates_roles_and_unavailable_authority(self) -> None:
        s = self.subject
        v = vote(s, "r1")
        second = vote(s, "r2")
        invalid = (
            (v, v),
            (v, replace(second, review_ref=v.review_ref)),
            (replace(v, reviewer=TARGET.operator),),
            (replace(v, meaning=True),),
            (replace(v, accuracy=3),),
            (replace(v, meaning=0),),
            (replace(v, subject=sha("altered")),),
            (replace(v, role="adjudicator"),),
            (replace(v, timestamp="2026-12-28T15:30:01Z"),),
            (replace(v, timestamp="2026-12-28T15:29:59Z"),),
            (replace(v, reason="uncontrolled text"),),
            (replace(v, review_ref="free text"),),
            (v, second, vote(s, "r3", role="adjudicator")),
            (v, replace(second, accuracy=1), vote(s, "r3")),
        )
        for i, rows in enumerate(invalid):
            with self.subTest(case=i), self.assertRaises(ValueError):
                self.judge(lambda p, t: rows if t == s else agree(p, t))
        with self.assertRaisesRegex(ValueError, "duplicate"):
            self.judge(
                lambda p, t: (
                    vote(t, "r1", review_ref=sha("unique-once")),
                    vote(t, "r2"),
                )
            )

        def unavailable(p: str, t: str) -> tuple[Vote, ...]:
            raise RuntimeError("untrusted raw error")

        with self.assertRaisesRegex(ValueError, "authority unavailable"):
            self.judge(unavailable)
        with self.assertRaises(ValueError):
            review(self.store, self.bound, verified_votes=agree, now=self.now - 1)

    def test_actor_substitution_and_workload_rebinding_fail_before_disclosure(
        self,
    ) -> None:
        for changed in (
            replace(self.bound, target=replace(TARGET, operator=sha("different"))),
            replace(self.bound, scope=b"{}"),
            replace(self.bound, work=tuple(reversed(self.bound.work))),
        ):
            with self.assertRaises(ValueError):
                review_packet(self.store, changed)

    def test_mismatched_ledger_and_immutable_observations_are_rejected(self) -> None:
        for kind in (
            "f14_receipt",
            "f14_meter_event",
            "f14_langfuse",
            "f14_facts",
            "f14_grade",
            "f14_observation",
        ):
            with (
                self.subTest(kind=kind),
                self.assertRaisesRegex(sqlite3.IntegrityError, "immutable"),
            ):
                self.store.db.execute(
                    "UPDATE objects SET payload=? WHERE kind=?",
                    (pack("changed"), kind),
                )
        original = self.store.db.execute(
            "SELECT payload FROM budgets WHERE identity=?", (RUN,)
        ).fetchone()[0]
        for field, value in (
            ("cost", 1),
            ("tokens", 1),
            ("calls", 9),
            ("reason", "cancelled"),
            ("pending", {"11": 1}),
        ):
            self.store.db.execute(
                "UPDATE budgets SET payload=? WHERE identity=?",
                (pack(dict(unpack(original), **{field: value})), RUN),
            )
            with self.assertRaisesRegex(ValueError, "inconsistent"):
                review_packet(self.store, self.bound)
        self.store.db.execute(
            "UPDATE budgets SET payload=? WHERE identity=?", (original, RUN)
        )
        self.store.db.execute(
            "UPDATE attempts SET outcome='unknown' WHERE experiment=? AND ticket=1",
            (RUN,),
        )
        with self.assertRaisesRegex(ValueError, "mismatch"):
            self.judge(agree)

    def test_changes_during_vote_callback_invalidate_even_complete_reviews(
        self,
    ) -> None:
        def mutate(p: str, s: str) -> tuple[Vote, ...]:
            if s == self.subject:
                self.store.db.execute(
                    "UPDATE experiments SET state='blocked' WHERE identity=?", (RUN,)
                )
            return agree(p, s)

        with self.assertRaisesRegex(ValueError, "binding changed"):
            self.judge(mutate)

    def test_rehashed_observation_cannot_replace_reconciled_quality(self) -> None:
        observed = json.loads(self.store.get("f14_observation", RUN))
        observed["quality"]["means"]["candidate"] = 0.4
        raw = pack(canonical(observed))
        self.store.db.execute(
            "UPDATE experiments SET report=? WHERE identity=?", (digest(raw), RUN)
        )
        original = self.store.get

        def substitute(kind: str, key: str) -> Any:
            return (
                canonical(observed)
                if kind == "f14_observation"
                else original(kind, key)
            )

        with patch.object(self.store, "get", substitute), self.assertRaises(ValueError):
            self.judge(agree)
