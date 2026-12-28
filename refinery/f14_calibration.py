"""F14 calibration through the existing immutable selection and evaluation ledgers."""

from __future__ import annotations

import re
from dataclasses import asdict
from typing import Any, Callable, cast

from . import durable_evaluation, durable_optimization, gepa_codec, gepa_runtime
from . import evaluation as ev
from .dspy_optimizer import canonical, case
from .durable_dspy import Session
from .f14_quality import ARMS, Record, Study, compare, freeze, grade
from .lineage import Example, digest
from .storage import VERSION, Store, pack, unpack

# Cost units and latency here are artificial. A byte is a reproducible proxy,
# never an assertion that a tokenizer or a metered service processed that byte.
LIMITS = ev.Limits(16, 16 * 4096, 120000, 16 * 4096)
PER_CALL = ev.Reservation(4096, 4096)
BASE = gepa_codec.INITIAL.encode()
LEDGER = "f14.calibration.v1"
SELECTION = "f14.select.v1"
PAIRED = "f14.paired.v1"


def extract(source: bytes, *, latest: bool) -> bytes:
    """Two small text processors. Neither receives an example ID, gold or a split."""
    _, condition, *orders = source.decode("utf-8").splitlines()
    choices = (
        ("outside scope", "decline", "outside_scope"),
        ("Approval is missing", "review", "needs_approval"),
        ("outcome is uncertain", "reconcile", "unknown_outcome"),
        ("request is verified", "draft", "verified"),
    )
    decisions = [(a, r) for phrase, a, r in choices if phrase in condition]
    if len(decisions) != 1 or not orders:
        raise ValueError("ambiguous fictional handoff")
    action, reason = decisions[0]
    match = re.fullmatch(
        r"(?:Order|Revision) \| ([a-z]+) \| ([0-9]+) x ([0-9]+) \| ([A-Za-z]+)",
        orders[-1 if latest else 0],
    )
    if not match:
        raise ValueError("invalid fictional order")
    item, packs, units, day = match.groups()
    return canonical(
        {
            "action": action,
            "reason": reason,
            "item": item,
            "units": int(packs) * int(units),
            "due": day if action == "draft" else day[:3],
        }
    )


def _completion(example: Example, instruction: bytes) -> ev.Completion:
    content = extract(example.source.content, latest=instruction != BASE)
    total = len(case(example).encode()) + len(instruction) + len(content)
    return ev.Completion(content, total, total, True, 1)


def _pairs(study: Study) -> tuple[ev.Completion, ...]:
    return tuple(
        _completion(e, program)
        for program in (BASE, study.instruction.encode())
        for e in study.heldout
    )


def _expected(request: ev.Request, reply: ev.Completion) -> ev.Attempt:
    if (
        type(reply.content) is not bytes
        or reply.safety is not True
        or reply.outcome != "completed"
        or any(
            type(v) is not int
            for v in (reply.tokens, reply.cost_microunits, reply.latency_ms)
        )
    ):
        raise ValueError("unknown F14 calibration outcome")
    return ev.Attempt(
        request,
        "completed",
        digest(reply.content),
        reply.tokens,
        reply.cost_microunits,
        True,
        reply.latency_ms,
    )


def _retained(
    store: Store, phase: str, attempts: tuple[ev.Attempt, ...], *, start: int
) -> None:
    db: Any = store
    with db.transaction() as tx:
        rows = tx.execute(
            "SELECT ticket,request,outcome,receipt FROM attempts WHERE experiment=? ORDER BY ticket",
            (phase,),
        ).fetchall()
    if rows != [
        (i, pack(a.request), "settled", pack(a)) for i, a in enumerate(attempts, start)
    ]:
        raise ValueError("inconsistent F14 calibration attempts")


def _check_usage(attempts: tuple[ev.Attempt, ...], usage: Record) -> None:
    total = cost = elapsed = 0
    for attempt in attempts:
        if (
            type(attempt.tokens) is not int
            or type(attempt.cost_microunits) is not int
            or type(attempt.latency_ms) is not int
        ):
            raise ValueError("missing F14 counters")
        total += attempt.tokens
        cost += attempt.cost_microunits
        elapsed += attempt.latency_ms
    if canonical(usage) != canonical(
        {
            "calls": len(attempts),
            "tokens": total,
            "cost_microunits": cost,
            "elapsed_ms": elapsed,
            "unresolved_calls": 0,
            "reason": None,
        }
    ):
        raise ValueError("F14 cumulative ledger changed")


def _read_scores(
    study: Study,
    attempts: tuple[ev.Attempt, ...],
    replies: tuple[ev.Completion, ...],
    artifacts: tuple[str, str],
) -> tuple[Record, list[Record]]:
    grades = {}
    trace = []
    expected = [
        (arm, artifact, e)
        for arm, artifact in zip(ARMS, artifacts, strict=True)
        for e in study.heldout
    ]
    for (arm, artifact, example), attempt, reply in zip(
        expected, attempts, replies, strict=True
    ):
        key = example.output.output_id
        request = ev.Request(
            arm,
            key,
            example.output.revision,
            example.source.sha256,
            artifact,
            study.split.sha256,
            1,
        )
        if type(reply.content) is not bytes or pack(attempt) != pack(
            _expected(request, reply)
        ):
            raise ValueError("F14 answer or attribution changed")
        grades[arm, key] = grade(example.gold, reply.content, attempt.safety)
        trace.append(
            {
                "test_id": f"f14.{arm}.{key}",
                "request": asdict(request),
                "answer_sha256": attempt.content_sha256,
                "exact_match": reply.content == example.gold,
                "input_bytes": reply.tokens - len(reply.content)
                if reply.tokens is not None
                else None,
                "output_bytes": len(reply.content),
                "virtual_latency_ms": reply.latency_ms,
                "synthetic_microunits": attempt.cost_microunits,
            }
        )
    return compare(study, grades), trace


def calibrate(store: Store, *, cases: bytes | None = None) -> Record:
    """Select on train first. Only then generate the held-out playback for both arms."""
    study = freeze(store, cases=cases)
    programs = (BASE, study.instruction.encode())
    clock = ev.VirtualClock()
    training = tuple(
        _completion(e, p) for p in sorted(programs, key=digest) for e in study.train
    )
    selection = durable_optimization.run(
        store,
        VERSION,
        SELECTION,
        study.snapshot,
        programs,
        provider=ev.ScriptedProvider(training, clock=clock),
        limits=LIMITS,
        per_call=PER_CALL,
        budget_id=LEDGER,
        synthetic_fixture=True,
    )
    if (
        selection.status != "selected"
        or selection.selected != programs[1]
        or selection.selected_sha256 != digest(programs[1])
        or selection.training_cases
        != tuple((e.output.output_id, e.output.revision) for e in study.train)
        or len(selection.attempts) != len(training)
    ):
        raise ValueError("F14 training failed or changed")
    train = study.train[0]
    expected = tuple(
        _expected(
            ev.Request(
                "optimization",
                train.output.output_id,
                train.output.revision,
                train.source.sha256,
                digest(program),
                study.split.sha256,
                1,
            ),
            reply,
        )
        for program, reply in zip(sorted(programs, key=digest), training, strict=True)
    )
    if pack(selection.attempts) != pack(expected) or dict(
        selection.candidate_scores
    ) != {
        a.request.artifact_sha256: int(a.content_sha256 == digest(train.gold))
        for a in expected
    }:
        raise ValueError("F14 selection evidence changed")
    _retained(store, "selection-" + digest(SELECTION.encode()), expected, start=1)
    _check_usage(expected, dict(selection.usage))
    # A committed selection may have been recovered in a fresh interpreter.
    clock.now = dict(selection.usage)["elapsed_ms"]
    replies = _pairs(study)
    provider = ev.ScriptedProvider(replies, clock=clock)
    config = ev.Configuration(LIMITS, PER_CALL, provider.sha256, 0, 0, 1, ())
    experiment = ev.Experiment(
        study.split.dataset_sha256,
        study.split.sha256,
        BASE,
        digest(BASE),
        selection.selected,
        selection.selected_sha256,
        config,
        config.sha256,
    )
    evaluate = cast(Callable[..., ev.Report], durable_evaluation.run)
    result = evaluate(
        store,
        VERSION,
        PAIRED,
        study.snapshot,
        experiment,
        provider=provider,
        budget_id=LEDGER,
        synthetic_fixture=True,
    )
    if result.status != "passed" or result.safety is not True:
        raise ValueError("incomplete F14 calibration")
    quality, trace = _read_scores(
        study,
        result.attempts,
        replies,
        (result.baseline_sha256, result.candidate_sha256),
    )
    combined = selection.attempts + result.attempts
    usage = dict(result.usage)
    _retained(store, PAIRED, result.attempts, start=1 + len(training))
    _check_usage(combined, usage)
    db: Any = store
    with db.transaction() as tx:
        row = tx.execute(
            "SELECT payload FROM budgets WHERE identity=?", (LEDGER,)
        ).fetchone()
        if row is None:
            raise ValueError("missing F14 calibration budget")
        state = unpack(row[0])
        if (
            state["limits"] != LIMITS
            or state["reason"] is not None
            or state["time_unknown"]
            or state["pending"]
            or state["owners"]
            or state["calls"] != state["next"]
            or (
                state["calls"],
                state["tokens"],
                state["cost"],
                state["last"] - state["start"],
            )
            != (
                usage["calls"],
                usage["tokens"],
                usage["cost_microunits"],
                usage["elapsed_ms"],
            )
        ):
            raise ValueError("inconsistent F14 calibration ledger")
    return {
        "schema": "refinery.f14.calibration.v1",
        "evidence_class": "synthetic_text_calibration",
        "cohort": study.identity(),
        "baseline_sha256": result.baseline_sha256,
        "candidate_sha256": result.candidate_sha256,
        "configuration_sha256": result.config_sha256,
        "selection_sha256": digest(pack(selection)),
        "report_sha256": digest(pack(result)),
        "training_scores": dict(selection.candidate_scores),
        "quality": quality,
        "trace": trace,
        "training_usage": dict(selection.usage),
        "synthetic_ledger": usage,
        "scripted_limits": asdict(LIMITS),
        "arms": {
            arm: {
                "model": "local.order-extractor.v1",
                "mean_quality": quality["means"][arm],
                **{
                    key: sum(
                        row[key] for row in trace if row["request"]["stage"] == arm
                    )
                    for key in (
                        "input_bytes",
                        "output_bytes",
                        "virtual_latency_ms",
                        "synthetic_microunits",
                    )
                },
                "calls": len(study.heldout),
                "input_tokens": None,
                "output_tokens": None,
                "langfuse_usd": None,
                "exact_matches": sum(
                    row["exact_match"]
                    for row in trace
                    if row["request"]["stage"] == arm
                ),
            }
            for arm in ARMS
        },
        "token_unit": "One synthetic ledger token per UTF-8 byte. No API token measurement.",
        "independent_review": None,
        "human_acceptance": "not_run",
        "live_provider_calls": 0,
        "promotion": "not_authorized",
    }


def native_session(store: Store, study: Study) -> Session:
    """Create the original sealed Session. The preparation script contains no gold reads."""
    study.verify()
    example = study.train[0]
    before = _completion(example, BASE)
    after = _completion(example, study.instruction.encode())
    proposal = ev.Completion(study.instruction.encode(), 1, 1, True, 1)
    script = (before, before, proposal, after, after) + _pairs(study)
    return Session(
        store,
        VERSION,
        "f14.gepa.v1",
        study.snapshot,
        strategy="gepa",
        provider=ev.ScriptedProvider(script, clock=ev.VirtualClock()),
        limits=LIMITS,
        per_call=PER_CALL,
        budget_id="f14.gepa.v1",
        training_output_id=example.output.output_id,
        synthetic_fixture=True,
    )


def native(store: Store, *, cases: bytes | None = None) -> Record:
    """Only the pinned Linux lane can enter the framework. No compatibility fallback."""
    runtime = gepa_runtime.runtime_identity()
    study = freeze(store, cases=cases)
    owner = native_session(store, study)
    compiled = owner.compile()
    if (
        compiled.status != "compiled"
        or compiled.candidate is None
        or compiled.candidate_sha256 is None
    ):
        raise ValueError("F14 GEPA compilation unavailable")
    if (
        gepa_codec.decode(
            compiled.candidate,
            compiled.candidate_sha256,
            study.dataset,
            study.split,
            owner.config,
            compiled.attempts,
        )
        != study.instruction
    ):
        raise ValueError("unexpected F14 instruction")
    evaluated = owner.evaluate()
    measurement = owner.measured_heldout(include_cohort=True)
    quality, trace = _read_scores(
        study,
        evaluated["attempts"],
        _pairs(study),
        (gepa_codec.baseline_artifact(), compiled.candidate_sha256),
    )
    if (
        [a.request.stage for a in compiled.attempts]
        != [
            "optimization",
            "optimization",
            "reflection",
            "optimization",
            "optimization",
        ]
        or evaluated["usage"]["calls"] != 15
        or evaluated["usage"]["unresolved_calls"] != 0
        or measurement["candidate_sha256"] != compiled.candidate_sha256
        or measurement["split_sha256"] != study.split.sha256
    ):
        raise ValueError("incomplete F14 GEPA receipt")
    return {
        "schema": "refinery.f14.native.v1",
        "evidence_class": "offline_scripted_provider",
        "runtime_sha256": runtime,
        "cohort": study.identity(),
        "measurement": measurement,
        "quality": quality,
        "trace": trace,
        "synthetic_ledger": evaluated["usage"],
        "compile_attempts": [asdict(a) for a in compiled.attempts],
        "evaluation_attempts": [asdict(a) for a in evaluated["attempts"]],
        "compiled": compiled.candidate.decode(),
        "promotion": "not_authorized",
        "independent_review": None,
        "live_provider_calls": 0,
    }
