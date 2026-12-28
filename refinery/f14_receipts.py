"""One F14 workload, short-context price estimates and sanitized trace readback."""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import asdict, dataclass, field, fields
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, TypeGuard

from . import gepa_codec
from .dspy_optimizer import canonical, case
from .evaluation import Limits, Reservation
from .f14_quality import ARMS, Record, Study, fingerprint
from .lineage import digest

MODEL = "gpt-6.2-sol"
ORIGIN = "https://api.openai.com/v1/responses"
ENVIRONMENT = "nd-api-evaluation"
SESSION_PREFIX = "ND-API-01-20261228-"
CACHED_INPUT_NANOS = 100
PRICE_DATE = "2026-12-28"
PROPOSAL_MICROS = 8_000_000
PORTFOLIO_MICROS = 27_000_000
INPUT_MAX, OUTPUT_MAX = 2048, 512
PROVIDER_MS = 30_000
METER_MS = 45_000
# Standard short, uncached USD per million = micro-USD per token.
INPUT_RATE, OUTPUT_RATE = 2, 10
RESERVE = Reservation(
    INPUT_MAX + OUTPUT_MAX, INPUT_MAX * INPUT_RATE + OUTPUT_MAX * OUTPUT_RATE
)
BOUND = Limits(10, 10 * RESERVE.tokens, 900_000, 10 * RESERVE.cost_microunits)
RECEIPT_SCHEMA = "refinery.f14.receipts.v1"


def pricing() -> Record:
    """The planning volume is for both arms combined. Model scenarios are alternatives."""
    scenarios = {}
    for model, (in_rate, out_rate) in (
        (MODEL, (INPUT_RATE, OUTPUT_RATE)),
        ("gpt-6.3-astra", (8, 40)),
    ):
        per_arm = 100_000 * in_rate + 50_000 * out_rate
        scenarios[model] = {
            "input_usd_per_million": in_rate,
            "output_usd_per_million": out_rate,
            "estimated_usd_micros": 2 * per_arm,
            "equal_volume_per_arm_estimate": {
                "input_tokens": 100_000,
                "output_tokens": 50_000,
                "usd_micros": per_arm,
            },
        }
    return {
        "evidence_class": "estimated_only",
        "as_of": PRICE_DATE,
        "basis": "Standard short context, no cache discount, surcharges or tool use.",
        "source": "https://developers.openai.com/api/docs/pricing",
        "combined_input_tokens": 200_000,
        "combined_output_tokens": 100_000,
        "alternatives": scenarios,
        "proposal_ceiling_usd_micros": PROPOSAL_MICROS,
        "portfolio_ceiling_usd_micros": PORTFOLIO_MICROS,
        "bounded_run": {
            "model": MODEL,
            "calls": BOUND.calls,
            "cached_input_usd_nanos_per_token": CACHED_INPUT_NANOS,
            "accounting": "Langfuse modeled usage",
            "input_tokens_per_call_max": INPUT_MAX,
            "output_tokens_per_call_max": OUTPUT_MAX,
            "usd_micros_max": BOUND.cost_microunits,
            "each_arm": {
                "calls": BOUND.calls // 2,
                "input_tokens_max": INPUT_MAX * (BOUND.calls // 2),
                "output_tokens_max": OUTPUT_MAX * (BOUND.calls // 2),
                "usd_micros_max": BOUND.cost_microunits // 2,
            },
            "time_ms": BOUND.time_ms,
            "provider_ms_per_call": PROVIDER_MS,
            "meter_ms_per_call": METER_MS,
            "retries": 0,
            "concurrency": 1,
        },
    }


def is_sha(value: object) -> TypeGuard[str]:
    return type(value) is str and re.fullmatch("[0-9a-f]{64}", value) is not None


def integer(value: object, maximum: int, minimum: int = 0) -> bool:
    return type(value) is int and minimum <= value <= maximum


def utc(value: str) -> int:
    if type(value) is not str or not re.fullmatch(
        r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z", value
    ):
        raise ValueError("UTC second timestamp required")
    return int(
        datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ")
        .replace(tzinfo=timezone.utc)
        .timestamp()
    )


@dataclass(frozen=True)
class Work:
    arm: str
    key: str
    source_sha256: str
    artifact_sha256: str
    body: bytes = field(repr=False)

    @property
    def test_id(self) -> str:
        return f"f14.{self.arm}.{self.key}"

    @property
    def request_sha256(self) -> str:
        return fingerprint(
            [
                self.test_id,
                self.source_sha256,
                self.artifact_sha256,
                ORIGIN,
                digest(self.body),
            ]
        )


def workload(study: Study, compiled_sha256: str) -> tuple[Work, ...]:
    """Freeze exactly one text-only request per arm and case. No gold or review data."""
    study.verify()
    if not is_sha(compiled_sha256) or compiled_sha256 in {
        gepa_codec.baseline_artifact(),
        digest(study.instruction.encode()),
    }:
        raise ValueError("distinct compiled artifact required")
    result = []
    for arm in ARMS:
        baseline = arm == "baseline"
        for example in study.heldout:
            body = canonical(
                {
                    "model": MODEL,
                    "input": case(example),
                    "instructions": gepa_codec.INITIAL
                    if baseline
                    else study.instruction,
                    "max_output_tokens": OUTPUT_MAX,
                    "tools": [],
                    "tool_choice": "none",
                    "store": False,
                    "service_tier": "default",
                    "stream": False,
                }
            )
            if len(body) > INPUT_MAX:
                raise ValueError("oversized F14 input")
            result.append(
                Work(
                    arm,
                    example.output.output_id,
                    example.source.sha256,
                    gepa_codec.baseline_artifact() if baseline else compiled_sha256,
                    body,
                )
            )
    if len(result) != BOUND.calls:
        raise ValueError("F14 workload changed")
    return tuple(result)


def run_slug(scope: str) -> str:
    if not is_sha(scope):
        raise ValueError("invalid F14 scope")
    return "f14-" + scope[:32]


@dataclass(frozen=True)
class MeterEvent:
    """Only sanitized inputs accepted by the worker 1 meter."""

    worker: int
    run: str
    receipt: str
    model: str
    input: int
    cached: int
    output: int

    def check(self) -> None:
        if (
            not integer(self.worker, 1, 1)
            or type(self.run) is not str
            or not re.fullmatch("f14-[0-9a-f]{32}", self.run)
            or not is_sha(self.receipt)
            or self.model != MODEL
            or not integer(self.input, INPUT_MAX, 1)
            or not integer(self.cached, self.input)
            or not integer(self.output, OUTPUT_MAX)
        ):
            raise ValueError("invalid worker 1 meter event")

    def estimated_nanos(self) -> int:
        return (
            (self.input - self.cached) * INPUT_RATE * 1000
            + self.cached * CACHED_INPUT_NANOS
            + self.output * OUTPUT_RATE * 1000
        )

    def validate(self, result: Any) -> int:
        self.check()
        return _readback(self, result, synthetic=False)


def _readback(event: MeterEvent, result: Any, *, synthetic: bool) -> int:
    environment = "nd-api-synthetic" if synthetic else ENVIRONMENT
    trace = digest((environment + event.receipt).encode())[:32]
    usage = {"input": event.input - event.cached, "output": event.output}
    if event.cached:
        usage["input_cached_tokens"] = event.cached
    if type(result) is not dict or type(result.get("langfuse_usd")) not in (float, int):
        raise ValueError("missing Langfuse cost")
    expected = {
        "session": SESSION_PREFIX + event.run,
        "trace": trace,
        "observation": digest(trace.encode())[:16],
        "environment": environment,
        "usage": usage,
        "langfuse_usd": result["langfuse_usd"],
        "synthetic": synthetic,
    }
    if canonical(result) != canonical(expected):
        raise ValueError("Langfuse identity or usage mismatch")
    # Preserve raw modeled dollars. Allow binary serialization noise below 0.001 nanodollars.
    reported = Decimal(str(result["langfuse_usd"])) * 1_000_000_000
    if (
        not reported.is_finite()
        or reported <= 0
        or abs(reported - event.estimated_nanos()) > Decimal("0.001")
    ):
        raise ValueError("unpriced or unexpected Langfuse cost")
    return int(reported.to_integral_value())


def check_synthetic(result: Record) -> None:
    """Only read the coordinator's pre-existing example. Never invoke the meter for it."""
    sample = MeterEvent(1, "check", digest(b"1check"), MODEL, 10, 0, 2)
    if _readback(sample, result, synthetic=True) != 40_000:
        raise ValueError("worker 1 meter sample mismatch")


@dataclass(frozen=True)
class Receipt:
    test_id: str
    model: str
    timestamp: str
    input_tokens: int
    cached_input_tokens: int
    output_tokens: int
    langfuse_usd_nanos: int
    cumulative_usd_nanos: int
    receipt_ref: str
    request_sha256: str
    answer_sha256: str
    scope_sha256: str
    latency_ms: int
    evidence_class: str
    langfuse: Record

    def event(self) -> MeterEvent:
        return MeterEvent(
            1,
            run_slug(self.scope_sha256),
            self.receipt_ref,
            self.model,
            self.input_tokens,
            self.cached_input_tokens,
            self.output_tokens,
        )

    @property
    def ledger_micros(self) -> int:
        """SQLiteBudget accounts in whole micro-USD. Round each settled call upward."""
        return (self.langfuse_usd_nanos + 999) // 1000

    def check(
        self,
        item: Work,
        scope: str,
        cumulative: int,
        previous: int,
        latest: int,
    ) -> None:
        if (
            self.evidence_class != "langfuse_modeled"
            or self.test_id != item.test_id
            or self.request_sha256 != item.request_sha256
            or self.scope_sha256 != scope
            or not is_sha(self.answer_sha256)
            or not previous <= utc(self.timestamp) <= latest
            or not integer(self.latency_ms, BOUND.time_ms - 1)
            or not integer(self.langfuse_usd_nanos, RESERVE.cost_microunits * 1000, 1)
            or not integer(self.cumulative_usd_nanos, BOUND.cost_microunits * 1000, 1)
            or self.cumulative_usd_nanos != cumulative + self.langfuse_usd_nanos
            or self.event().validate(self.langfuse) != self.langfuse_usd_nanos
        ):
            raise ValueError("F14 trace or price mismatch")


def receipt(raw: Any) -> Receipt:
    if type(raw) is not dict or set(raw) != {f.name for f in fields(Receipt)}:
        raise ValueError("invalid sanitized receipt")
    return Receipt(**raw)


def _totals(rows: list[Receipt] | None) -> Record:
    return {
        "model": MODEL,
        "calls": len(rows) if rows else None,
        **{
            key: sum(getattr(row, key) for row in rows) if rows else None
            for key in (
                "input_tokens",
                "cached_input_tokens",
                "output_tokens",
                "latency_ms",
                "langfuse_usd_nanos",
                "ledger_micros",
            )
        },
        "standard_estimate_usd_nanos": sum(
            row.event().estimated_nanos() for row in rows
        )
        if rows
        else None,
        "langfuse_usd": sum(r.langfuse_usd_nanos for r in rows) / 1_000_000_000
        if rows
        else None,
    }


def reconcile(
    work: tuple[Work, ...],
    scope: str,
    rows: list[Any],
    *,
    earliest: int,
    latest: int,
) -> Record:
    """Read-only structural reconciliation. Never authenticate a file or grant a run."""
    if (
        not is_sha(scope)
        or type(earliest) is not int
        or type(latest) is not int
        or not 0 <= latest - earliest < BOUND.time_ms // 1000
        or type(rows) is not list
        or len(rows) > 2 * BOUND.calls
        or len(work) != BOUND.calls
        or len({item.test_id for item in work}) != len(work)
        or tuple(item.arm for item in work) != ("baseline",) * 5 + ("candidate",) * 5
        or any(
            (a.key, a.source_sha256) != (b.key, b.source_sha256)
            for a, b in zip(work[:5], work[5:], strict=True)
        )
    ):
        raise ValueError("invalid F14 trace inventory")
    expected = {item.test_id: item for item in work}
    counts: Counter[str] = Counter()
    seen: set[str] = set()
    valid: list[Receipt] = []
    issues: Counter[str] = Counter()
    previous, cumulative = earliest, 0
    for index, raw in enumerate(rows):
        if (
            type(raw) is not dict
            or type(raw.get("test_id")) is not str
            or raw["test_id"] not in expected
        ):
            issues["unmatched"] += 1
            continue
        key = raw["test_id"]
        counts[key] += 1
        ref = raw.get("receipt_ref")
        if counts[key] > 1 or (is_sha(ref) and ref in seen):
            issues["duplicate"] += 1
            continue
        if is_sha(ref):
            seen.add(ref)
        if raw.get("evidence_class") == "estimated":
            issues["estimated"] += 1
            continue
        if any(raw.get(f.name) is None for f in fields(Receipt)):
            issues["missing_fields"] += 1
            continue
        try:
            entry = receipt(raw)
            if index >= len(work) or key != work[index].test_id:
                raise ValueError("unexpected order")
            entry.check(expected[key], scope, cumulative, previous, latest)
        except (TypeError, ValueError, OverflowError):
            issues["invalid"] += 1
            continue
        cumulative = entry.cumulative_usd_nanos
        previous = utc(entry.timestamp)
        valid.append(entry)
    missing = sorted(set(expected) - set(counts))
    if missing:
        issues["missing"] = len(missing)
    latency = sum(r.latency_ms for r in valid)
    if latency >= BOUND.time_ms or any(r.latency_ms > PROVIDER_MS for r in valid):
        issues["time_exhausted"] += 1
    elif latency >= (latest - earliest + 1) * 1000:
        # The two UTC boundaries are recorded to whole seconds. Calls are serial.
        issues["impossible_duration"] += 1
    matched = not issues and len(valid) == len(work)
    return {
        "schema": RECEIPT_SCHEMA,
        "basis": "Measured tokens and Langfuse modeled usage cost",
        "matched": matched,
        "authenticated": False,
        "expected_calls": len(work),
        "provided_rows": len(rows),
        "issues": dict(issues),
        "missing_test_ids": missing,
        "valid_rows": len(valid),
        "total": _totals(valid if matched else None),
        "arms": {
            arm: _totals(
                [r for r in valid if expected[r.test_id].arm == arm]
                if matched
                else None
            )
            for arm in ARMS
        },
        "receipt_set_sha256": fingerprint([asdict(r) for r in valid])
        if matched
        else None,
    }
