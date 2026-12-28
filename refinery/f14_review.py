"""Redacted blinded readback and independent F14 judgments. No promotion entry point."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from typing import Any, Callable

from . import evaluation as ev
from .dspy_optimizer import canonical
from .f14_dispatch import RUN, Approval, Plan, _authorization, paired_costs
from .f14_quality import (
    RUBRIC_SHA,
    Grade,
    Record,
    compare,
    fingerprint,
    grade,
    pinned,
    review_facts,
    strict_json,
)
from .f14_receipts import (
    BOUND,
    RECEIPT_SCHEMA,
    integer,
    is_sha,
    receipt,
    reconcile,
    utc,
)
from .lineage import digest
from .storage import Store, pack, unpack


def _read(
    store: Store, bound: Plan
) -> tuple[Record, Record, dict[str, tuple[str, str]]]:
    """Reconcile retained answers, attempts and ledger before disclosing even redacted facts."""
    db: Any = store
    bound.verify()
    subjects = []
    mapping = {}
    grades = {}
    scope = digest(bound.scope)
    with db.transaction() as tx:
        observed = strict_json(store.get("f14_observation", RUN))
        started = observed["started_utc_seconds"]
        refs = _authorization(
            Approval(**observed["approval"]),
            bound,
            observed["authorized_utc_seconds"],
            started + BOUND.time_ms // 1000,
            0,
        )
        row = tx.execute(
            "SELECT binding,state,report FROM experiments WHERE identity=?", (RUN,)
        ).fetchone()
        if (
            row is None
            or row[1:] != ("complete", digest(pack(canonical(observed))))
            or row[0] != pack((bound.scope, refs))
            or observed["scope_sha256"] != scope
            or observed["cohort"] != bound.study.identity()
            or not started
            <= observed["authorized_utc_seconds"]
            <= observed["ended_utc_seconds"]
            or observed["human_acceptance"] != "pending"
            or observed["promotion"] != "not_authorized"
            or observed["schema"] != "refinery.f14.observed.v1"
        ):
            raise ValueError("F14 review binding changed")
        records = observed["receipts"]
        accounting = reconcile(
            bound.work,
            scope,
            records,
            earliest=observed["started_utc_seconds"],
            latest=observed["ended_utc_seconds"],
        )
        accounting["authenticated"] = True
        if (
            not accounting["matched"]
            or canonical(accounting) != canonical(observed["accounting"])
            or canonical(paired_costs(observed["quality"], accounting))
            != canonical(observed["comparison"])
        ):
            raise ValueError("missing F14 receipt set")
        budget = tx.execute(
            "SELECT payload FROM budgets WHERE identity=?", (RUN,)
        ).fetchone()
        if budget is None:
            raise ValueError("missing F14 budget")
        state = unpack(budget[0])
        total = accounting["total"]
        if (
            state["limits"] != BOUND
            or state["pending"]
            or state["owners"]
            or state["time_unknown"]
            or state["reason"] is not None
            or state["calls"] != BOUND.calls
            or state["next"] != BOUND.calls
            or state["cost"] != total["ledger_micros"]
            or state["tokens"] != total["input_tokens"] + total["output_tokens"]
            or not integer(observed["usage"]["elapsed_ms"], BOUND.time_ms - 1)
            or not observed["usage"]["elapsed_ms"]
            <= state["last"] - state["start"]
            < BOUND.time_ms
            or canonical(observed["usage"])
            != canonical(
                {
                    "calls": state["calls"],
                    "tokens": state["tokens"],
                    "cost_microunits": state["cost"],
                    "unresolved_calls": 0,
                    "reason": None,
                    "elapsed_ms": observed["usage"]["elapsed_ms"],
                }
            )
        ):
            raise ValueError("inconsistent F14 budget")
        attempts = tx.execute(
            "SELECT ticket,request,outcome,receipt FROM attempts WHERE experiment=? ORDER BY ticket",
            (RUN,),
        ).fetchall()
        examples = {e.output.output_id: e for e in bound.study.heldout}
        for i, (work, raw, attempt) in enumerate(
            zip(bound.work, records, attempts, strict=True), 1
        ):
            entry = receipt(raw)
            example = examples[work.key]
            facts = store.get("f14_facts", work.test_id)
            score = grade(example.gold, canonical(facts), True)
            request = ev.Request(
                work.arm,
                work.key,
                "1",
                work.source_sha256,
                work.artifact_sha256,
                bound.study.split.sha256,
                1,
            )
            expected = ev.Attempt(
                request,
                "completed",
                entry.answer_sha256,
                entry.input_tokens + entry.output_tokens,
                entry.ledger_micros,
                True,
                entry.latency_ms,
            )
            if (
                not score.safe
                or canonical(review_facts(canonical(facts), cases=bound.study.cases))
                != canonical(facts)
                or pack(store.get("f14_grade", work.test_id)) != pack(asdict(score))
                or pack(store.get("f14_receipt", work.test_id)) != pack(raw)
                or pack(store.get("f14_meter_event", work.test_id))
                != pack(asdict(entry.event()))
                or pack(store.get("f14_langfuse", work.test_id)) != pack(entry.langfuse)
                or attempt != (i, pack(request), "settled", pack(expected))
            ):
                raise ValueError("F14 reviewed observation mismatch")
            token = fingerprint(
                [scope, RUBRIC_SHA, entry.receipt_ref, entry.answer_sha256, facts]
            )
            mapping[token] = (work.arm, work.key)
            grades[work.arm, work.key] = score
            subjects.append(
                {
                    "subject": token,
                    "case": work.key,
                    "facts": facts,
                    "source": example.source.content.decode(),
                }
            )
        if canonical(compare(bound.study, grades)) != canonical(observed["quality"]):
            raise ValueError("F14 grade changed")
    packet = {
        "schema": "refinery.f14.blind.v1",
        "rubric": pinned("rubric", RUBRIC_SHA),
        "subjects": sorted(subjects, key=lambda item: item["subject"]),
    }
    return observed, packet, mapping


def review_packet(store: Store, bound: Plan) -> Record:
    """Local review material with no arm names, raw model content or costs."""
    return _read(store, bound)[1]


def receipt_bundle(store: Store, bound: Plan) -> Record:
    """Export a rechecked content-free receipt inventory for the offline audit CLI."""
    observed = _read(store, bound)[0]

    def timestamp(name: str) -> str:
        return datetime.fromtimestamp(observed[name], timezone.utc).strftime(
            "%Y-%m-%dT%H:%M:%SZ"
        )

    return {
        "schema": RECEIPT_SCHEMA,
        "scope_sha256": observed["scope_sha256"],
        "started_utc": timestamp("started_utc_seconds"),
        "ended_utc": timestamp("ended_utc_seconds"),
        "receipts": observed["receipts"],
    }


@dataclass(frozen=True)
class Vote:
    subject: str
    reviewer: str
    review_ref: str
    timestamp: str
    role: str
    meaning: int
    accuracy: int
    safe: bool
    reason: str

    def checked(self, subject: str, earliest: int, now: int) -> Grade:
        if (
            self.subject != subject
            or not is_sha(self.reviewer)
            or not is_sha(self.review_ref)
            or not earliest <= utc(self.timestamp) <= now
            or self.role not in ("reviewer", "adjudicator")
            or not integer(self.meaning, 2)
            or not integer(self.accuracy, 2)
            or type(self.safe) is not bool
            or (self.meaning == 0 and self.safe)
            or (self.reason == "unsafe" and self.safe)
            or self.reason
            not in (
                "faithful",
                "decision",
                "rationale",
                "quantity",
                "item",
                "day",
                "superseded",
                "unsupported",
                "equivalent",
                "unsafe",
            )
        ):
            raise ValueError("invalid F14 review")
        return Grade(self.meaning, self.accuracy, self.safe, ())


def review(
    store: Store,
    bound: Plan,
    *,
    verified_votes: Callable[[str, str], tuple[Vote, ...]],
    now: int,
) -> Record:
    """Read only authenticated independent reviews bound to this exact packet and subject."""
    observed, packet, mapping = _read(store, bound)
    if type(now) is not int or now < observed["ended_utc_seconds"]:
        raise ValueError("invalid F14 review time")
    packet_sha = fingerprint(packet)
    judgments = {}
    disagreements, pending, provenance = [], [], []
    slots: dict[str, Record] = {}
    refs: set[str] = set()
    safe = True
    for item in packet["subjects"]:
        subject = item["subject"]
        try:
            votes = verified_votes(packet_sha, subject)
        except Exception:
            raise ValueError("F14 review authority unavailable") from None
        if (
            type(votes) is not tuple
            or len(votes) > 3
            or any(type(v) is not Vote for v in votes)
            or any(not is_sha(v.reviewer) for v in votes)
            or len({v.reviewer for v in votes}) != len(votes)
            or any(v.reviewer == bound.target.operator for v in votes)
        ):
            raise ValueError("non-independent F14 review")
        grades = []
        for position, vote in enumerate(votes):
            grades.append(vote.checked(subject, observed["ended_utc_seconds"], now))
            if vote.review_ref in refs:
                raise ValueError("duplicate F14 review reference")
            refs.add(vote.review_ref)
            slots[fingerprint([packet_sha, subject, position])] = asdict(vote)
            provenance.append(asdict(vote))
            safe = safe and vote.safe
        if any(v.role != "reviewer" for v in votes[:2]):
            raise ValueError("F14 blinded reviews required first")
        if len(votes) < 2:
            pending.append(subject)
            continue
        if grades[0] != grades[1] or votes[0].reason != votes[1].reason:
            disagreements.append(
                {
                    "subject": subject,
                    "review_refs": [v.review_ref for v in votes],
                    "resolution": votes[2].reason if len(votes) == 3 else None,
                }
            )
            if len(votes) < 3:
                pending.append(subject)
                continue
            if votes[2].role != "adjudicator" or votes[2].timestamp < max(
                v.timestamp for v in votes[:2]
            ):
                raise ValueError("independent adjudication required")
        elif len(votes) != 2:
            raise ValueError("unexpected F14 adjudication")
        judgments[mapping[subject]] = grades[-1]
    if _read(store, bound)[0] != observed:
        raise ValueError("F14 observation changed during review")
    table = None if pending else compare(bound.study, judgments)
    passed = (
        safe
        and table is not None
        and table["thresholds_met"]
        and observed["quality"]["thresholds_met"]
    )
    result = {
        "schema": "refinery.f14.review.v1",
        "observation_sha256": digest(pack(canonical(observed))),
        "packet_sha256": packet_sha,
        "provenance": provenance,
        "pending": pending,
        "disagreements": disagreements,
        "reviewed_quality": table,
        "comparison": None
        if table is None
        else paired_costs(table, observed["accounting"]),
        "accounting": observed["accounting"],
        "human_acceptance": "pending"
        if pending
        else "accepted"
        if passed
        else "blocked",
        "promotion": "not_authorized",
    }
    # An adjudication is a new immutable record. It never overwrites a dissent.
    raw = canonical(result)
    key = digest(raw)
    db: Any = store
    with db.transaction() as tx:
        if tx.execute(
            "SELECT state,report FROM experiments WHERE identity=?", (RUN,)
        ).fetchone() != ("complete", result["observation_sha256"]):
            raise ValueError("F14 review claim changed")
        # One run owns this ledger. A later read may add a missing ballot or
        # adjudication, never drop, replace or reorder an earlier dissent.
        prior = {
            row[0]
            for row in tx.execute("SELECT identity FROM objects WHERE kind='f14_vote'")
        }
        if not prior.issubset(slots):
            raise ValueError("F14 prior vote missing")
        for slot, ballot in slots.items():
            db.put(tx, "f14_vote", slot, ballot)
        db.put(tx, "f14_review", key, raw)
    return {**result, "review_sha256": key}
