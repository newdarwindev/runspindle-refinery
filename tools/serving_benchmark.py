"""Run the locked offline packet benchmark with python -m tools.serving_benchmark."""

from __future__ import annotations

import json
import sys
from typing import Any

from tools import serving_packets as task

LOCK_SHA256 = "5ac1e6797754dc564e2e4731ef65b1dbdcdd8076502a958f1ebcb0a716f2e191"


def qualify() -> tuple[tuple[task.Case, ...], dict[str, Any]]:
    """No inference until bytes, labels, policy, bounds and both checks agree."""
    raw = task.LOCK.read_bytes()
    task.ensure(task.digest(raw) == LOCK_SHA256)
    rows = task.cases()
    plan = task.manifest(rows)
    task.ensure(task.encode(plan) == task.encode(json.loads(raw)))
    task.ensure(0 < task.BOUND * task.CALLS <= task.LIMIT_MICROUSD == 3_000_000)
    answers = {r.name: r.expected for r in rows}
    task.ensure(task.cross_check(rows) == answers)
    task.ensure({r.name: task.validate(r.packet) for r in rows} == answers)
    return rows, plan


def report() -> dict[str, Any]:
    rows, plan = qualify()
    return {
        "classification": "offline_fictional_decision_benchmark",
        "lock_sha256": LOCK_SHA256,
        "plan": plan,
        "independent_sql_agreements": len(rows),
        "deterministic": task.score(
            rows, {r.name: task.validate(r.packet) for r in rows}
        ),
        "model": task.score(rows, {}),
        "provider_requests": 0,
        "metered_usage": None,
        "worker_spend_microusd": 0,
        "remaining_worker_microusd": task.LIMIT_MICROUSD,
        "service_accepted": False,
        "rollback_accepted": False,
    }


def main() -> int:
    if len(sys.argv) != 1:
        print("Offline mode takes no arguments.", file=sys.stderr)
        return 2
    try:
        print(json.dumps(report(), sort_keys=True, indent=2))
    except Exception:
        print("Offline benchmark failed qualification.", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
