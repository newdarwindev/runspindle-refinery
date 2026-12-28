"""Offline reconciliation of one F14 review and its downstream serving gates.

Inputs are independently selected, sanitized snapshots. A digest binds bytes,
not the identity of a reviewer. This module has no provider, loader or grant API.
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime
from typing import Any

VERSION = "runspindle.serving-review.v1"
LIMIT = 262_144
F14 = "runspindle-refinery#9"
F15 = "runspindle-refinery#10"
ADAPTER = "runspindle-refinery#134"
H11 = "runspindle#25"

# Each dependency has a single identity across the register. In particular H11
# consumes F14 and F15 evidence by reference, never by copying their ledgers.
GATES = {
    "funding": "Confirm the separate combined spend, call, token and time limits.",
    "eligibility": "Verify the authorized project, eligible grant, expiry and balance.",
    "accounting": "Reconcile reservations, optimization, reflection, retries and final usage.",
    "quality": "Review one matched F14 comparison against the locked metric and thresholds.",
    "safety": "Verify safety, exclusions and absence of held-out leakage.",
    "approval": "Authenticate exact bytes, evidence, target, generation and predecessor.",
    "recovery": "Witness restart, concurrency and loaded identity with no replay of uncertain effects.",
    "serving": "Witness actual candidate output attribution on the approved disposable target.",
    "preservation": "Verify failed loading preserves previously approved output and digest.",
    "rollback": "Observe the retained predecessor and independently attributed output after rollback.",
    "composition": "Verify the exact joint Core and Refinery pins and the shared ledger.",
    "owner_serving": "Obtain the responsible owner's independent serving qualification.",
    "owner_rollback": "Obtain the responsible owner's independent rollback qualification.",
}
REQUIREMENTS = {
    F14: ("funding", "eligibility", "accounting", "quality", "safety"),
    ADAPTER: ("approval", "recovery", "preservation", "rollback"),
    F15: ("serving", "owner_serving", "owner_rollback"),
    H11: ("composition",),
}
DEPENDS = {F14: (), ADAPTER: (), F15: (F14, ADAPTER), H11: (F14, F15)}
# A trace is a non-overlapping stage total, including all attempts in that stage.
# Overhead, when present, contains optimization/reflection work outside the pair.
STAGES = {
    "overhead": "candidate",
    "baseline": "baseline",
    "candidate": "candidate",
    "serving": "candidate",
    "preservation": "candidate",
    "rollback": "predecessor",
}
WORKLOAD = (
    "dataset_sha256",
    "split_sha256",
    "cohort_sha256",
    "heldout_cases",
    "metric_sha256",
    "configuration_sha256",
    "model",
)
SCOPE = (
    *WORKLOAD,
    "baseline_sha256",
    "candidate_sha256",
    "predecessor_sha256",
    "evaluation_sha256",
    "policy_sha256",
    "target_sha256",
    "generation",
)
TRACE = (
    "stage",
    "classification",
    "receipt_sha256",
    "test_id",
    "model",
    "timestamp_utc",
    "scope_sha256",
    "workload_sha256",
    "artifact_sha256",
    "input_tokens",
    "output_tokens",
    "metered_microusd",
    "cash_charged_microusd",
    "cumulative_microusd",
    "estimated_microusd",
)
NUMBERS = ("input_tokens", "output_tokens", "metered_microusd", "cumulative_microusd")
Record = dict[str, Any]


def _require(condition: bool) -> None:
    if not condition:
        raise ValueError("invalid serving review")


def _unique(pairs: list[tuple[str, Any]]) -> Record:
    result: Record = {}
    for key, value in pairs:
        _require(key not in result)
        result[key] = value
    return result


def _shape(value: Any, fields: tuple[str, ...]) -> None:
    _require(type(value) is dict and set(value) == set(fields))


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def identity(record: Record) -> str:
    return sha256(json.dumps(record, sort_keys=True, separators=(",", ":")).encode())


def _digest(value: Any) -> None:
    _require(type(value) is str and re.fullmatch(r"[0-9a-f]{64}", value) is not None)


def _alias(value: Any) -> None:
    _require(
        type(value) is str
        and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,95}", value) is not None
    )


def _count(value: Any) -> None:
    _require(type(value) is int and 0 <= value < 2**63)


def _time(value: Any) -> datetime:
    _require(
        type(value) is str
        and re.fullmatch(
            r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(\.[0-9]{1,6})?Z",
            value,
        )
        is not None
    )
    return datetime.fromisoformat(value)


def _scope(value: Any) -> tuple[str | None, str | None]:
    if value is None:
        return None, None
    _shape(value, SCOPE)
    for name in SCOPE:
        if name.endswith("_sha256"):
            _digest(value[name])
    _alias(value["model"])
    _count(value["generation"])
    _require(value["generation"] > 0)
    _count(value["heldout_cases"])
    _require(1 <= value["heldout_cases"] <= 1000)
    _require(
        value["candidate_sha256"]
        not in (value["baseline_sha256"], value["predecessor_sha256"])
    )
    return identity(value), identity({name: value[name] for name in WORKLOAD})


def _traces(
    doc: Record, scope: str | None, workload: str | None, seen: set[str]
) -> Record:
    rows = doc["traces"]
    _require(type(rows) is list and len(rows) <= 64)
    observed: list[Record] = []
    tests: set[str] = set()
    stages: set[str] = set()
    problems: set[str] = set()
    total = cash = 0
    cash_known = True
    last: datetime | None = None
    for row in rows:
        _shape(row, TRACE)
        stage = row["stage"]
        kind = row["classification"]
        _require(type(stage) is str and stage in STAGES)
        _require(kind in ("measured", "estimated", "missing", "synthetic"))
        for key in (
            "receipt_sha256",
            "scope_sha256",
            "workload_sha256",
            "artifact_sha256",
        ):
            if row[key] is not None:
                _digest(row[key])
        for key in ("test_id", "model"):
            if row[key] is not None:
                _alias(row[key])
        for key in (*NUMBERS, "cash_charged_microusd", "estimated_microusd"):
            if row[key] is not None:
                _count(row[key])
        if kind != "measured":
            _require(
                all(
                    row[k] is None
                    for k in (
                        "metered_microusd",
                        "cash_charged_microusd",
                        "cumulative_microusd",
                    )
                )
            )
        _require((kind == "estimated") == (row["estimated_microusd"] is not None))
        missing = [
            k
            for k in TRACE
            if row[k] is None
            and k not in ("cash_charged_microusd", "estimated_microusd")
        ]
        when = _time(row["timestamp_utc"]) if row["timestamp_utc"] is not None else None
        ref, test = row["receipt_sha256"], row["test_id"]
        duplicate = stage in stages or ref in seen or test in tests
        stages.add(stage)
        if ref is not None:
            seen.add(ref)
        if test is not None:
            tests.add(test)
        status = kind
        if duplicate:
            status = "duplicated"
        elif kind == "measured":
            if missing or scope is None:
                status = "missing"
            elif (
                row["scope_sha256"] != scope
                or row["model"] != doc["scope"]["model"]
                or row["workload_sha256"] != workload
                or row["artifact_sha256"] != doc["scope"][STAGES[stage] + "_sha256"]
            ):
                status = "unmatched"
            elif (
                when is None
                or when > _time(doc["as_of_utc"])
                or (last is not None and when < last)
            ):
                status = "invalid_time"
            elif row["cumulative_microusd"] != total + row["metered_microusd"]:
                status = "cost_conflict"
            else:
                last = when
                total = row["cumulative_microusd"]
                if row["cash_charged_microusd"] is None:
                    cash_known = False
                else:
                    cash += row["cash_charged_microusd"]
                    _count(cash)
        if status != "measured":
            problems.add(status)
        # Never echo caller-supplied aliases, provider content or raw diagnostics.
        observed.append(
            {
                "stage": stage,
                "receipt_sha256": ref,
                "status": status,
                "classification": kind,
                "missing_fields": missing,
                "timestamp_utc": row["timestamp_utc"],
                "estimated_microusd": row["estimated_microusd"],
                "test_id_sha256": sha256(test.encode()) if test is not None else None,
                "model_sha256": sha256(row["model"].encode())
                if row["model"] is not None
                else None,
                **{k: row[k] for k in (*NUMBERS, "cash_charged_microusd")},
            }
        )
    if not {"baseline", "candidate"} <= stages:
        problems.add("missing_pair")
    if not problems and [r["stage"] for r in observed] != [
        s for s in STAGES if s in stages
    ]:
        problems.add("stage_order")
    return {
        "records": observed,
        "problems": sorted(problems),
        "missing_stages": [s for s in STAGES if s != "overhead" and s not in stages],
        "metered_microusd": None if problems else total,
        "cash_charged_microusd": cash if cash_known and not problems else None,
    }


def _review(data: bytes, expected_sha256: str) -> Record:
    _require(type(data) is bytes and 0 < len(data) <= LIMIT)
    _digest(expected_sha256)
    _require(sha256(data) == expected_sha256)
    doc = json.loads(data.decode("utf-8"), object_pairs_hook=_unique)
    _shape(
        doc,
        (
            "version",
            "as_of_utc",
            "api_ceiling_microusd",
            "review_authorized",
            "sanitized",
            "scope",
            "attestations",
            "traces",
        ),
    )
    _require(doc["version"] == VERSION)
    _count(doc["api_ceiling_microusd"])
    _require(doc["api_ceiling_microusd"] == 0)
    _require(doc["review_authorized"] is True and doc["sanitized"] is True)
    as_of = _time(doc["as_of_utc"])
    scope, workload = _scope(doc["scope"])
    proofs = doc["attestations"]
    _shape(proofs, tuple(GATES))
    gates: Record = {}
    seen: set[str] = set()
    for key, action in GATES.items():
        proof = proofs[key]
        status, ref = "missing", None
        if proof is not None:
            _shape(proof, ("scope_sha256", "receipt_sha256", "status", "timestamp_utc"))
            ref = proof["receipt_sha256"]
            _digest(ref)
            _digest(proof["scope_sha256"])
            _require(proof["status"] in ("reported", "denied", "unknown"))
            _require(_time(proof["timestamp_utc"]) <= as_of)
            status = proof["status"] if proof["scope_sha256"] == scope else "unmatched"
            if ref in seen:
                status = "duplicated"
            seen.add(ref)
        gates[key] = {"status": status, "receipt_sha256": ref, "required": action}

    traces = _traces(doc, scope, workload, seen)
    stops = [k for k in GATES if gates[k]["status"] != "reported"]
    if traces["problems"]:
        stops.append("trace")
    if any(key in stops for key in ("funding", "eligibility", "accounting")):
        # Without a reviewed funding/usage envelope even a coherent set of
        # numbers is not an attributable total.
        traces["metered_microusd"] = traces["cash_charged_microusd"] = None
    for stage in ("serving", "preservation", "rollback"):
        if stage in traces["missing_stages"] and stage not in stops:
            stops.append(stage + "_trace")
    quality_ready = not traces["problems"] and not set(REQUIREMENTS[F14]).intersection(
        stops
    )
    # Completeness is never independent authentication. Review authority ends
    # here even if every supplied reference is present and internally coherent.
    return {
        "version": "runspindle.serving-decision.v1",
        "as_of_utc": doc["as_of_utc"],
        "input_sha256": expected_sha256,
        "scope_sha256": scope,
        "decision": "deferred",
        "api_ceiling_microusd": 0,
        "api_dispatch_authorized": False,
        "service_accepted": False,
        "rollback_accepted": False,
        "independent_qualification": "required",
        "review": "stopped" if stops else "references_complete_pending_verification",
        "stop_reasons": stops,
        "first_stop": stops[0] if stops else None,
        "gates": gates,
        "tickets": {
            ticket: {
                "url": "https://github.com/newdarwindev/"
                + ticket.replace("#", "/issues/"),
                "requires": list(keys),
                "depends_on": list(DEPENDS[ticket]),
                "disposition": "upstream_only" if ticket == F14 else "deferred",
            }
            for ticket, keys in REQUIREMENTS.items()
        },
        "evaluation": {
            "source": F14,
            "reused_by": [F15, H11],
            "matched_evaluations": int(quality_ready),
            "comparison": "pending_independent_verification"
            if quality_ready
            else "withheld",
        },
        "historical_trace": traces,
    }


def review(data: bytes, *, expected_sha256: str) -> Record:
    """Check a bounded UTF-8 snapshot against a separately supplied digest."""
    try:
        return _review(data, expected_sha256)
    except (ValueError, TypeError, OverflowError, RecursionError):
        raise ValueError("invalid serving review") from None
