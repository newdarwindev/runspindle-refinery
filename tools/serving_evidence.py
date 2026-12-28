"""Recompute the published fictional-packet results without a provider or meter."""

from __future__ import annotations

import json
import sys
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from tools import serving_packets as task
from tools.serving_benchmark import LOCK_SHA256, qualify

EVIDENCE = task.ROOT / "docs/serving-packet-evidence.json"
PIN = "cf1a51e8ee7b6db16e4261f58fbf900ae6ec1385faf7c3419677d91529473ab1"
ACTIONS = {"A": "approve", "H": "hold", "R": "rollback"}
Record = dict[str, Any]


def _utc(value: str) -> datetime:
    stamp = datetime.fromisoformat(value)
    task.ensure(value.endswith("Z") and stamp.tzinfo == UTC)
    return stamp


def _usd(nano: int) -> str:
    return f"{Decimal(nano) / 1_000_000_000:.9f}"


def replay(data: Record) -> Record:
    """Check a public projection. Its commitments cannot attest to private events."""
    rows, plan = qualify()
    calls = data["calls"]
    task.ensure(type(calls) is list and len(calls) == task.CALLS)
    usage = dict.fromkeys(("input", "cached", "output", "reasoning_tokens"), 0)
    choices: dict[str, str] = {}
    commitments: set[str] = set()
    last = _utc(data["started_utc"])
    total = 0
    for n, (call, batch) in enumerate(zip(calls, task.batches(rows), strict=True), 1):
        sha = call["receipt_commitment_sha256"]
        task.ensure(task.is_digest(sha) and sha not in commitments)
        commitments.add(sha)
        task.ensure(
            call["test_id"] == f"{task.VERSION}-{n}"
            and type(call["attempt"]) is int
            and call["attempt"] == 1
            and call["model"] == task.MODEL
            and call["request_sha256"] == plan["requests"][n - 1]["sha256"]
        )
        reserved, created, settled = (
            _utc(call[k]) for k in ("reserved_utc", "created_utc", "settled_utc")
        )
        task.ensure(last <= reserved <= created <= settled)
        last = settled
        for key in usage:
            task.ensure(type(call[key]) is int)
            usage[key] += call[key]
        i, c, o = call["input"], call["cached"], call["output"]
        task.ensure(
            0 <= c <= i <= task.CONTEXT
            and i > 0
            and 0 <= call["reasoning_tokens"] <= o <= task.OUTPUT_LIMIT
        )
        amount = (i - c) * 100 + c * 10 + o * 500
        bound = task.BOUND * 1000
        task.ensure(
            0 < amount <= bound
            and total + bound <= task.LIMIT_MICROUSD * 1000
            and all(
                type(call[k]) is int
                for k in ("reserved_nanousd", "cost_nanousd", "cumulative_nanousd")
            )
            and call["reserved_nanousd"] == bound
            and call["cost_nanousd"] == amount
            and call["cumulative_nanousd"] == total + amount
        )
        total += amount
        actions = call["actions_in_request_order"]
        task.ensure(type(actions) is str and all(a in ACTIONS for a in actions))
        for row, action in zip(batch, actions, strict=True):
            choices[row.name] = ACTIONS[action]
    task.ensure(last.replace(microsecond=0) == _utc(data["ended_utc"]))
    metrics = task.score(rows, choices)
    counts = {
        k: [v["count"], v["denominator"]]
        for k, v in metrics["overall"].items()
        if isinstance(v, dict) and "denominator" in v
    }
    expected = {
        "scope": "ND-API-04 standalone only",
        "classification": "live_text_model_on_fictional_packets",
        "manifest_sha256": LOCK_SHA256,
        "started_utc": data["started_utc"],
        "ended_utc": data["ended_utc"],
        "model_availability_checks": 1,
        "attempts": task.CALLS,
        "retries": 0,
        "matched_observations": len(commitments),
        "unresolved_reservations": 0,
        "accounting_authority": "Langfuse",
        "usage": usage,
        "ceiling_usd": _usd(task.LIMIT_MICROUSD * 1000),
        "nominal_estimate_usd": _usd(plan["nominal_estimate_microusd"] * 1000),
        "worst_case_usd": _usd(task.CALLS * task.BOUND * 1000),
        "langfuse_modeled_usd": _usd(total),
        "remaining_authorized_usd": _usd(task.LIMIT_MICROUSD * 1000 - total),
        "F14_rerun": False,
        "service_accepted": False,
        "rollback_accepted": False,
        "counts": counts,
        "calls": calls,
    }
    task.ensure(task.encode(data) == task.encode(expected))
    return {"model": metrics, "usage": usage, "modeled_nanousd": total}


def main() -> int:
    try:
        raw = EVIDENCE.read_bytes()
        task.ensure(len(sys.argv) == 1 and task.digest(raw) == PIN)
        print(json.dumps(replay(json.loads(raw)), indent=2, sort_keys=True))
    except (OSError, ValueError, TypeError, KeyError):
        print("Unable to verify the pinned public evidence.", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
