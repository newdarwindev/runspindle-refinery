"""One cap-bound F14 evaluation through an explicitly injected, authorized helper.

The authorized helper owns the credential and origin pin. A separate worker 1
meter receives only hashed response identity and modeled usage inputs.
"""

from __future__ import annotations

import re
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Protocol

from . import evaluation as ev
from .dspy_optimizer import canonical
from .durable_evaluation import SQLiteBudget
from .f14_meter import Meter
from .f14_quality import (
    Record,
    Study,
    compare,
    freeze,
    grade,
    review_facts,
    strict_json,
)
from .f14_receipts import (
    BOUND,
    INPUT_MAX,
    METER_MS,
    MODEL,
    ORIGIN,
    PROPOSAL_MICROS,
    PROVIDER_MS,
    RESERVE,
    MeterEvent,
    Receipt,
    Work,
    integer,
    is_sha,
    pricing,
    reconcile,
    run_slug,
    utc,
    workload,
)
from .lineage import digest
from .storage import Store, pack, unpack

RUN = "nd-api-01.f14.v1"


@dataclass(frozen=True)
class Target:
    """Opaque hashes of pre-existing owner-approved bindings, never secrets."""

    organization: str
    project: str
    trace_project: str
    meter_revision: str
    host: str
    session: str
    operator: str
    helper_revision: str
    client_revision: str
    adapter_revision: str
    composition_revision: str
    component_revision: str
    lease_epoch: int


@dataclass(frozen=True)
class Approval:
    """A fresh observation from the trusted account authority, never loaded from JSON."""

    scope_sha256: str
    approval_ref: str
    qualification_ref: str
    independent_reviewer: str
    reservation_ref: str
    receipt_policy_ref: str
    observed_utc: str
    lease_end_utc: str
    proposal_remaining_micros: int
    reserved_usd_micros: int
    hard_cap_enforced: bool
    readback_ready: bool
    independent_qualification_verified: bool
    project_model_approved: bool
    disposable_isolated: bool
    handoff_ready: bool
    meter_verified: bool


@dataclass(frozen=True)
class Call:
    origin: str
    body: bytes = field(repr=False)
    test_id: str
    request_sha256: str
    approval: Approval
    remaining_ms: int
    maximum_input_tokens: int = INPUT_MAX
    maximum_usd_micros: int = RESERVE.cost_microunits


@dataclass(frozen=True)
class Response:
    """Response JSON in memory only, with an independently verified safety observation."""

    body: bytes = field(repr=False)
    safe: bool | None
    http_status: int = 200
    input_ceiling: int = INPUT_MAX


class Authority(Protocol):
    def current(self, scope: bytes) -> Approval | None:
        """Authenticate exact payloads, independent qualification, target and allocation."""
        ...


class Helper(Protocol):
    def send_once(self, call: Call) -> Response:
        """Recheck lease, input count and atomic proposal reservation, then POST once."""
        ...


@dataclass(frozen=True)
class Plan:
    study: Study
    target: Target
    work: tuple[Work, ...]
    scope: bytes = field(repr=False)

    def verify(self) -> Record:
        self.study.require_sealed()
        scope = strict_json(self.scope)
        if (
            type(scope) is not dict
            or scope.get("run") != RUN
            or canonical(scope.get("target")) != canonical(asdict(self.target))
            or scope.get("cohort") != self.study.identity()
            or not is_sha(scope.get("candidate_sha256"))
            or self.work != workload(self.study, scope["candidate_sha256"])
            or scope.get("requests")
            != [[w.test_id, w.request_sha256] for w in self.work]
            or scope.get("pricing") != pricing()
            or scope.get("origin") != ORIGIN
            or scope.get("model") != MODEL
            or canonical(scope.get("limits")) != canonical(asdict(BOUND))
            or canonical(scope.get("per_call")) != canonical(asdict(RESERVE))
            or scope.get("paid_stages") != ["baseline", "candidate"]
            or scope.get("currency") != "USD"
            or scope.get("promotion") != "not_authorized"
            or scope.get("baseline_sha256") != self.work[0].artifact_sha256
            or not is_sha(scope.get("native_evidence_sha256"))
            or not is_sha(scope.get("configuration_sha256"))
        ):
            raise ValueError("F14 plan changed")
        return scope


def plan(
    store: Store, target: Target, native_evidence: bytes, *, cases: bytes | None = None
) -> Plan:
    from tools.f14_native import validate_report

    if (
        type(target) is not Target
        or not integer(target.lease_epoch, 2**63 - 1, 1)
        or not all(is_sha(v) for k, v in asdict(target).items() if k != "lease_epoch")
    ):
        raise ValueError("unbound F14 target")
    report = strict_json(native_evidence, 1024 * 1024)
    validate_report(report, cases=cases)
    study = freeze(store, cases=cases)
    study.require_sealed()
    measured = report["runs"][0]["measurement"]
    work = workload(study, measured["candidate_sha256"])
    scope = canonical(
        {
            "run": RUN,
            "target": asdict(target),
            "origin": ORIGIN,
            "model": MODEL,
            "native_evidence_sha256": digest(native_evidence),
            "cohort": study.identity(),
            "candidate_sha256": measured["candidate_sha256"],
            "baseline_sha256": measured["baseline_sha256"],
            "configuration_sha256": measured["configuration_sha256"],
            "pricing": pricing(),
            "limits": asdict(BOUND),
            "per_call": asdict(RESERVE),
            "scripted_usage": report["runs"][0]["synthetic_ledger"],
            "requests": [[w.test_id, w.request_sha256] for w in work],
            "paid_stages": ["baseline", "candidate"],
            "currency": "USD",
            "promotion": "not_authorized",
        }
    )
    return Plan(study, target, work, scope)


def _authorization(
    approved: Approval | None,
    bound: Plan,
    now: int,
    deadline: int,
    spent: int,
) -> tuple[str, ...]:
    if type(approved) is not Approval:
        raise ev.Halt("approval_missing")
    refs = (
        approved.approval_ref,
        approved.qualification_ref,
        approved.independent_reviewer,
        approved.reservation_ref,
        approved.receipt_policy_ref,
    )
    if (
        approved.scope_sha256 != digest(bound.scope)
        or not all(is_sha(ref) for ref in refs)
        or len(set(refs)) != len(refs)
        or approved.independent_reviewer == bound.target.operator
        or not 0 <= now - utc(approved.observed_utc) <= 30
        or not now <= deadline < utc(approved.lease_end_utc)
        or not all(
            v is True
            for v in (
                approved.hard_cap_enforced,
                approved.readback_ready,
                approved.independent_qualification_verified,
                approved.project_model_approved,
                approved.disposable_isolated,
                approved.handoff_ready,
                approved.meter_verified,
            )
        )
        or not integer(
            approved.reserved_usd_micros, PROPOSAL_MICROS, BOUND.cost_microunits
        )
        or approved.reserved_usd_micros != BOUND.cost_microunits
        or not integer(
            approved.proposal_remaining_micros,
            PROPOSAL_MICROS,
            BOUND.cost_microunits - spent,
        )
    ):
        raise ev.Halt("approval_denied")
    return refs


def preflight(
    bound: Plan,
    authority: Authority,
    meter: Meter,
    *,
    utc_seconds: Callable[[], int] = lambda: int(time.time()),
) -> str:
    """Check fresh external evidence without opening a key source or claiming a run."""
    try:
        bound.verify()
        if meter.verify() != bound.target.meter_revision:
            raise ValueError("changed F14 meter")
        approved = authority.current(bound.scope)
        now = utc_seconds()
        _authorization(approved, bound, now, now + BOUND.time_ms // 1000, 0)
        return digest(bound.scope)
    except Exception:
        raise ev.Halt("preflight_denied") from None


def extract_usage(data: Record, scope: str) -> MeterEvent:
    """Hash the raw response ID in memory. Count all billed output, including reasoning."""
    if (
        type(data) is not dict
        or data.get("object") != "response"
        or type(data.get("id")) is not str
        or not re.fullmatch(r"resp_[A-Za-z0-9_-]{1,240}", data["id"])
        or data.get("model") != MODEL
        or data.get("service_tier") != "default"
        or type(data.get("usage")) is not dict
    ):
        raise ValueError("invalid F14 provider attribution")
    usage = data["usage"]
    details = usage.get("input_tokens_details")
    if type(details) is not dict or "cached_tokens" not in details:
        raise ValueError("invalid cache details")
    event = MeterEvent(
        1,
        run_slug(scope),
        digest(data["id"].encode()),
        data["model"],
        usage.get("input_tokens"),
        details["cached_tokens"],
        usage.get("output_tokens"),
    )
    event.check()
    output_details = usage.get("output_tokens_details")
    if type(output_details) is not dict or not integer(
        output_details.get("reasoning_tokens"), event.output
    ):
        raise ValueError("invalid reasoning details")
    if (
        not integer(usage.get("total_tokens"), RESERVE.tokens, 1)
        or usage["total_tokens"] != event.input + event.output
    ):
        raise ValueError("invalid F14 total tokens")
    return event


def parse_response(data: Record) -> bytes:
    """Validate content separately so malformed or incomplete outputs are still metered."""
    if (
        data.get("status") != "completed"
        or data.get("error") is not None
        or data.get("incomplete_details") is not None
        or type(data.get("output")) is not list
    ):
        raise ValueError("incomplete F14 response")
    output = data["output"]
    if any(
        type(part) is not dict or part.get("type") not in ("reasoning", "message")
        for part in output
    ):
        raise ValueError("unexpected F14 response item")
    messages = [part for part in output if part["type"] == "message"]
    if (
        len(messages) != 1
        or messages[0].get("role") != "assistant"
        or messages[0].get("status") != "completed"
    ):
        raise ValueError("unexpected F14 response role")
    content = messages[0].get("content")
    if (
        type(content) is not list
        or len(content) != 1
        or type(content[0]) is not dict
        or content[0].get("type") != "output_text"
        or type(content[0].get("text")) is not str
        or not 0 < len(content[0]["text"].encode()) <= 2048
    ):
        raise ValueError("invalid F14 answer")
    text: str = content[0]["text"]
    return text.encode()


def _claim(
    store: Store, bound: Plan, refs: tuple[str, ...], clock_ms: Callable[[], int]
) -> SQLiteBudget:
    db: Any = store
    with db.transaction() as tx:
        if tx.execute("SELECT 1 FROM experiments WHERE identity=?", (RUN,)).fetchone():
            raise ev.Halt("already_claimed")
        if tx.execute("SELECT 1 FROM budgets WHERE identity=?", (RUN,)).fetchone():
            raise ev.Halt("prior_budget")
        db.room(tx, "experiments")
        tx.execute(
            "INSERT INTO experiments VALUES(?,?,'running',NULL)",
            (RUN, pack((bound.scope, refs))),
        )
        return SQLiteBudget(store, RUN, BOUND, clock_ms=clock_ms, experiment=RUN)


def _now_ms() -> int:
    return time.monotonic_ns() // 1_000_000


def execute(
    store: Store,
    target: Target,
    native_evidence: bytes,
    *,
    authority: Authority,
    helper: Helper,
    meter: Meter,
    cases: bytes | None = None,
    live_opt_in: bool = False,
    cancelled: Callable[[], bool] = lambda: False,
    clock_ms: Callable[[], int] = _now_ms,
    utc_seconds: Callable[[], int] = lambda: int(time.time()),
) -> Record:
    """One-shot execution. Reentry never replays an external effect, even after interruption."""
    if live_opt_in is not True or authority is None or helper is None or meter is None:
        raise ev.Halt("live_not_authorized")
    bound = plan(store, target, native_evidence, cases=cases)
    ledger: Any = None
    db: Any = store
    scope = digest(bound.scope)
    started = utc_seconds()
    deadline = started + BOUND.time_ms // 1000
    start_ms = clock_ms()
    spent = 0
    cumulative_nanos = 0
    approvals: tuple[str, ...] | None = None
    rows: list[Record] = []
    seen: set[str] = set()
    grades = {}
    previous = started
    reason = "authorization_unavailable"

    def guard() -> Approval:
        nonlocal approvals
        if cancelled() is not False:
            raise ev.Halt("cancelled")
        if meter.verify() != target.meter_revision:
            raise ev.Halt("meter_changed")
        approved = authority.current(bound.scope)
        now = utc_seconds()
        current = _authorization(approved, bound, now, deadline, spent)
        if not isinstance(approved, Approval) or (
            approvals is not None and current != approvals
        ):
            raise ev.Halt("approval_changed")
        approvals = current
        if ledger is not None:
            ledger.check()
        if (
            not started <= now < deadline
            or not 0 <= clock_ms() - start_ms < BOUND.time_ms
        ):
            raise ev.Halt("time_exhausted")
        if cancelled() is not False:
            raise ev.Halt("cancelled")
        return approved

    try:
        initial = guard()
        authorized = utc_seconds()
        refs = _authorization(initial, bound, authorized, deadline, spent)
        ledger = _claim(store, bound, refs, clock_ms)
        for item in bound.work:
            guard()
            request = ev.Request(
                item.arm,
                item.key,
                "1",
                item.source_sha256,
                item.artifact_sha256,
                bound.study.split.sha256,
                1,
            )
            ticket = ledger.reserve(RESERVE, request=request)
            approved = guard()
            remaining = BOUND.time_ms - (clock_ms() - start_ms)
            if not METER_MS < remaining <= BOUND.time_ms:
                raise ev.Halt("time_exhausted")
            reason = "provider_outcome_unknown"
            sent_ms = clock_ms()
            try:
                response = helper.send_once(
                    Call(
                        ORIGIN,
                        item.body,
                        item.test_id,
                        item.request_sha256,
                        approved,
                        min(PROVIDER_MS, remaining - METER_MS),
                    )
                )
            except TimeoutError:
                raise ev.Halt("provider_timeout") from None
            except PermissionError:
                raise ev.Halt("provider_auth") from None
            if type(response) is not Response or not integer(
                response.http_status, 599, 100
            ):
                raise ev.Halt("invalid_provider_result")
            if response.http_status in (401, 403):
                raise ev.Halt("provider_auth")
            if response.http_status == 429:
                raise ev.Halt("provider_rate_limit")
            if response.http_status != 200:
                raise ev.Halt("provider_outcome_unknown")
            elapsed = clock_ms() - sent_ms
            received = utc_seconds()
            reason = "invalid_provider_result"
            body = strict_json(response.body)
            event = extract_usage(body, scope)
            if event.receipt in seen:
                raise ev.Halt("invalid_or_duplicate_reference")
            reason = "readback_unavailable"
            # Keep a crash-safe, content-free outbox before the one permitted
            # meter submission. A failed readback never authorizes another inference.
            with db.transaction() as tx:
                db.put(tx, "f14_meter_event", item.test_id, asdict(event))
            if meter.verify() != target.meter_revision:
                raise ev.Halt("meter_changed")
            readback = meter.submit(event)
            nanos = event.validate(readback)
            with db.transaction() as tx:
                db.put(tx, "f14_langfuse", item.test_id, readback)
            if not integer(response.input_ceiling, INPUT_MAX, event.input):
                raise ev.Halt("input_bound_mismatch")
            reason = "invalid_provider_result"
            answer = parse_response(body)
            inputs, outputs = event.input, event.output
            row = Receipt(
                item.test_id,
                event.model,
                datetime.fromtimestamp(received, timezone.utc).strftime(
                    "%Y-%m-%dT%H:%M:%SZ"
                ),
                inputs,
                event.cached,
                outputs,
                nanos,
                cumulative_nanos + nanos,
                event.receipt,
                item.request_sha256,
                digest(answer),
                scope,
                elapsed,
                "langfuse_modeled",
                readback,
            )
            row.check(item, scope, cumulative_nanos, previous, utc_seconds())
            example = next(
                e for e in bound.study.heldout if e.output.output_id == item.key
            )
            judgment = grade(example.gold, answer, response.safe)
            attempt = ev.Attempt(
                request,
                "completed",
                digest(answer),
                inputs + outputs,
                row.ledger_micros,
                judgment.safe,
                row.latency_ms,
            )
            # Persist the sanitized readback before settlement, including on cancellation.
            with db.transaction() as tx:
                db.put(tx, "f14_receipt", item.test_id, asdict(row))
                db.put(tx, "f14_grade", item.test_id, asdict(judgment))
                if judgment.safe:
                    db.put(
                        tx,
                        "f14_facts",
                        item.test_id,
                        review_facts(answer, cases=bound.study.cases),
                    )
            ledger.settle(
                ticket,
                tokens=inputs + outputs,
                cost_microunits=row.ledger_micros,
                receipt=attempt,
            )
            seen.add(row.receipt_ref)
            rows.append(asdict(row))
            grades[item.arm, item.key] = judgment
            spent += row.ledger_micros
            cumulative_nanos = row.cumulative_usd_nanos
            previous = utc(row.timestamp)
            if not judgment.safe:
                raise ev.Halt("unsafe_or_unknown")
            if elapsed > min(PROVIDER_MS, remaining - METER_MS):
                raise ev.Halt("time_exhausted")
            reason = "authorization_unavailable"
            guard()
        accounting = reconcile(
            bound.work, scope, rows, earliest=started, latest=utc_seconds()
        )
        usage = ledger.checked_snapshot()
        if (
            not accounting["matched"]
            or usage["calls"] != len(rows)
            or usage["cost_microunits"] != accounting["total"]["ledger_micros"]
            or usage["tokens"]
            != accounting["total"]["input_tokens"]
            + accounting["total"]["output_tokens"]
        ):
            raise ev.Halt("accounting_mismatch")
        accounting["authenticated"] = True
        result = {
            "schema": "refinery.f14.observed.v1",
            "scope_sha256": scope,
            "cohort": bound.study.identity(),
            "started_utc_seconds": started,
            "authorized_utc_seconds": authorized,
            "ended_utc_seconds": utc_seconds(),
            "approval": asdict(initial),
            "receipts": rows,
            "accounting": accounting,
            "usage": usage,
            "quality": compare(bound.study, grades),
            "human_acceptance": "pending",
            "promotion": "not_authorized",
        }
        result["comparison"] = paired_costs(result["quality"], accounting)
        guard()
        reason = "evidence_commit_failed"
        with db.transaction() as tx:
            sha = db.put(tx, "f14_observation", RUN, canonical(result))
            if (
                tx.execute(
                    "UPDATE experiments SET state='complete',report=? WHERE identity=? AND state='running' AND binding=?",
                    (sha, RUN, pack((bound.scope, refs))),
                ).rowcount
                != 1
            ):
                raise ev.Halt("claim_changed")
        return result
    except ev.Halt as exc:
        # Never persist arbitrary helper/provider exception messages.
        known = {
            "already_claimed",
            "prior_budget",
            "approval_missing",
            "approval_denied",
            "approval_changed",
            "time_exhausted",
            "invalid_clock",
            "cancelled",
            "invalid_or_duplicate_reference",
            "input_bound_mismatch",
            "unsafe_or_unknown",
            "accounting_mismatch",
            "claim_changed",
            "meter_changed",
            "provider_timeout",
            "provider_auth",
            "provider_rate_limit",
            "invalid_provider_result",
        }
        if exc.args and type(exc.args[0]) is str and exc.args[0] in known:
            reason = exc.args[0]
    except Exception:
        pass
    if ledger is not None:
        ledger.stop(reason)
        with db.transaction() as tx:
            tx.execute(
                "UPDATE experiments SET state='blocked' WHERE identity=? AND state='running' AND binding=?",
                (RUN, pack((bound.scope, refs))),
            )
    raise ev.Halt(reason) from None


def paired_costs(quality: Record, accounting: Record) -> Record:
    """Attach a cost comparison only after every call in both arms was reconciled."""
    if (
        not accounting["matched"]
        or not accounting["authenticated"]
        or quality["n_pairs"] != 5
    ):
        raise ValueError("incomplete F14 comparison")
    arms = {
        arm: {
            "mean_quality": quality["means"][arm],
            **accounting["arms"][arm],
        }
        for arm in ("baseline", "candidate")
    }
    if any(row["model"] != MODEL or row["calls"] != 5 for row in arms.values()):
        raise ValueError("unmatched F14 comparison")
    return {
        "arms": arms,
        "quality_delta": quality["delta"],
        "paired_family_bootstrap_95": quality["paired_family_bootstrap_95"],
        "langfuse_delta_usd_nanos": arms["candidate"]["langfuse_usd_nanos"]
        - arms["baseline"]["langfuse_usd_nanos"],
    }


def exposure(store: Store) -> Record:
    """Local read-only triage after interruption. Never retry, refund or infer a charge."""
    db: Any = store
    with db.transaction() as tx:
        run = tx.execute(
            "SELECT state,binding FROM experiments WHERE identity=?", (RUN,)
        ).fetchone()
        budget = tx.execute(
            "SELECT payload FROM budgets WHERE identity=?", (RUN,)
        ).fetchone()
        if (
            run is None
            or budget is None
            or run[0] not in {"running", "blocked", "complete"}
        ):
            raise ValueError("missing F14 run or ledger")
        state = unpack(budget[0])
        rows = tx.execute(
            "SELECT ticket,request,outcome,receipt FROM attempts WHERE experiment=? ORDER BY ticket",
            (RUN,),
        ).fetchall()
        pending = {}
        seen: set[str] = set()
        modeled = 0
        scope = digest(unpack(run[1])[0])
        cost = tokens = 0
        if len(rows) > BOUND.calls or state["limits"] != BOUND:
            raise ValueError("invalid F14 ledger")
        for i, (ticket, request, outcome, raw) in enumerate(rows, 1):
            if ticket != i:
                raise ValueError("F14 ticket changed")
            req = unpack(request)
            test_id = f"f14.{req.stage}.{req.output_id}"
            observed = tx.execute(
                "SELECT 1 FROM objects WHERE kind='f14_langfuse' AND identity=?",
                (test_id,),
            ).fetchone()
            if observed:
                event = MeterEvent(**store.get("f14_meter_event", test_id))
                if event.receipt in seen or event.run != run_slug(scope):
                    raise ValueError("duplicate or unbound meter event")
                seen.add(event.receipt)
                amount = event.validate(store.get("f14_langfuse", test_id))
                modeled += amount
            if outcome == "unknown":
                pending[str(ticket)] = RESERVE
                continue
            attempt = unpack(raw)
            if (
                outcome != "settled"
                or not observed
                or type(attempt) is not ev.Attempt
                or pack(attempt.request) != request
                or attempt.tokens != event.input + event.output
                or attempt.cost_microunits != (amount + 999) // 1000
                or not integer(attempt.cost_microunits, RESERVE.cost_microunits, 1)
                or not integer(attempt.tokens, RESERVE.tokens, 1)
            ):
                raise ValueError("invalid F14 settlement")
            cost += attempt.cost_microunits
            tokens += attempt.tokens
        if (
            (state["calls"], state["tokens"], state["cost"])
            != (len(rows), tokens, cost)
            or state["pending"] != pending
            or set(state["owners"]) != set(pending)
            or (
                run[0] == "complete"
                and (len(rows) != BOUND.calls or pending or state["reason"] is not None)
            )
        ):
            raise ValueError("inconsistent F14 exposure")
        return {
            "state": run[0],
            "scope_sha256": scope,
            "verified_observations": len(seen),
            "verified_langfuse_usd_nanos": modeled if seen else None,
            "reserved_calls": len(rows),
            "settled_calls": len(rows) - len(pending),
            "unresolved_reservations": len(pending),
            "held_usd_micros": len(pending) * RESERVE.cost_microunits,
            "settled_ledger_micros": cost if len(rows) > len(pending) else None,
            "complete_ledger_micros": cost if rows and not pending else None,
            "retry_authorized": False,
        }


def recover_meter(store: Store, bound: Plan, meter: Meter) -> Record:
    """Reconcile a blocked call by resubmitting only its immutable, idempotent meter input.

    This entry point cannot issue inference, reopen a run or release a reservation.
    An existing verified observation is returned without another submission.
    """
    bound.verify()
    pending = exposure(store)
    if (
        pending["scope_sha256"] != digest(bound.scope)
        or pending["state"] != "blocked"
        or pending["unresolved_reservations"] != 1
        or meter.verify() != bound.target.meter_revision
    ):
        raise ValueError("no recoverable F14 meter event")
    db: Any = store
    ticket = pending["reserved_calls"]
    work = bound.work[ticket - 1]
    expected = ev.Request(
        work.arm,
        work.key,
        "1",
        work.source_sha256,
        work.artifact_sha256,
        bound.study.split.sha256,
        1,
    )

    def retrieve(tx: Any) -> MeterEvent:
        row = tx.execute(
            "SELECT request,outcome FROM attempts WHERE experiment=? AND ticket=?",
            (RUN, ticket),
        ).fetchone()
        if row != (pack(expected), "unknown"):
            raise ValueError("invalid F14 pending ownership")
        event = MeterEvent(**store.get("f14_meter_event", work.test_id))
        event.check()
        if event.run != run_slug(pending["scope_sha256"]):
            raise ValueError("F14 meter scope changed")
        return event

    with db.transaction() as tx:
        event = retrieve(tx)
        if tx.execute(
            "SELECT 1 FROM objects WHERE kind='f14_langfuse' AND identity=?",
            (work.test_id,),
        ).fetchone():
            existing: Record = store.get("f14_langfuse", work.test_id)
            event.validate(existing)
            return existing
    try:
        result = meter.submit(event)
        event.validate(result)
    except Exception:
        raise ev.Halt("readback_unavailable") from None
    with db.transaction() as tx:
        if retrieve(tx) != event:
            raise ValueError("F14 meter event changed")
        db.put(tx, "f14_langfuse", work.test_id, result)
    return result
