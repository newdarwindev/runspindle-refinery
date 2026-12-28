#!/usr/bin/env python3
"""Run local F14 calibration or audit already sanitized evidence. No live CLI."""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from refinery import evaluation as ev  # noqa: E402
from refinery.f14_calibration import calibrate  # noqa: E402
from refinery.f14_meter import LangfuseMeter, inspect_sample  # noqa: E402
from refinery.f14_quality import (  # noqa: E402
    ARMS,
    Record,
    Study,
    freeze,
    manifest,
    strict_json,
)
from refinery.f14_receipts import (  # noqa: E402
    BOUND,
    RECEIPT_SCHEMA,
    pricing,
    reconcile,
    utc,
    workload,
)
from refinery.storage import Store  # noqa: E402
from refinery.tether_dependency import bounded_file  # noqa: E402
from tools.f14_native import source_hashes, validate_report  # noqa: E402


def readiness(study: Study, native: bytes | None = None) -> Record:
    missing = [
        "independent_native_and_dataset_qualification",
        "owner_bound_project_model_payload_and_lease",
        "disposable_isolated_target_and_verified_trace_project",
        "enforceable_worker_1_worst_case_reservation",
        "approved_in_memory_helper_and_worker_1_langfuse_readback",
    ]
    if study.cases is None:
        missing.insert(0, "sealed_evaluation_cohort")
    compiled = None
    if native is None:
        missing.insert(0, "pinned_native_f14_report")
    else:
        report = strict_json(native, 1024 * 1024)
        validate_report(report, cases=study.cases)
        compiled = report["runs"][0]["measurement"]["candidate_sha256"]
    return {
        "schema": "refinery.f14.readiness.v1",
        "evidence_class": "offline_only",
        "launch": "NO_GO",
        "unverified_in_this_process": missing,
        "compiled_sha256": compiled,
        "cohort": study.identity(),
        "pricing": pricing(),
        "expected_test_ids": [
            f"f14.{a}.{e.output.output_id}" for a in ARMS for e in study.heldout
        ],
        "authorized_receipts_supplied": 0,
        "receipt_status": "missing",
        "model_usage": "unmeasured",
        "meter": {"worker": 1, "status": "not_checked", "submissions": 0},
        "langfuse_usd": None,
        "live_provider_calls": 0,
        "human_acceptance": "not_run",
        "promotion": "not_authorized",
        "sources": source_hashes(),
    }


def audit(study: Study, raw: bytes, native: bytes) -> Record:
    verified = readiness(study, native)
    evidence = strict_json(raw)
    if (
        type(evidence) is not dict
        or set(evidence)
        != {
            "schema",
            "scope_sha256",
            "started_utc",
            "ended_utc",
            "receipts",
        }
        or evidence["schema"] != RECEIPT_SCHEMA
    ):
        raise ValueError("invalid F14 receipt file")
    start, end = utc(evidence["started_utc"]), utc(evidence["ended_utc"])
    if not 0 <= end - start < BOUND.time_ms // 1000:
        raise ValueError("invalid F14 time window")
    return reconcile(
        workload(study, verified["compiled_sha256"]),
        evidence["scope_sha256"],
        evidence["receipts"],
        earliest=start,
        latest=end,
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("calibrate", "preflight", "audit"))
    parser.add_argument(
        "--database", type=Path, help="optional private SQLite calibration store"
    )
    parser.add_argument(
        "--cases",
        type=Path,
        help="exact sealed fictional cohort, requires private file output",
    )
    parser.add_argument("--native", type=Path, help="existing pinned F14 runner report")
    parser.add_argument("--receipts", type=Path, help="existing sanitized receipt set")
    parser.add_argument(
        "--meter",
        type=Path,
        help="preflight only, inspect an existing wrapper without invoking it",
    )
    parser.add_argument(
        "--meter-sha256", help="approved digest of the external wrapper"
    )
    parser.add_argument(
        "--sample", type=Path, help="pre-existing synthetic meter check file"
    )
    parser.add_argument("--output", type=Path, help="new JSON file, defaults to stdout")
    args = parser.parse_args()
    if args.cases and not args.output:
        parser.error("sealed evidence requires --output")
    supplied = (args.meter, args.meter_sha256, args.sample)
    if any(supplied) and (not all(supplied) or args.action != "preflight"):
        parser.error(
            "meter preflight requires --meter, --meter-sha256 and --sample together"
        )
    if (
        args.action == "audit"
        and (not args.receipts or not args.native)
        or args.action != "audit"
        and args.receipts
        or args.action != "calibrate"
        and args.database
        or args.action == "calibrate"
        and args.native
    ):
        parser.error(
            "use --database only for calibration and supply both evidence files for audit"
        )
    try:
        if args.output and os.path.lexists(args.output):
            raise ValueError("would replace evidence")
        if args.database and (
            args.database.is_symlink()
            or (args.database.exists() and not args.database.is_file())
        ):
            raise ValueError("invalid calibration database")
        cases = bounded_file(args.cases, 65536) if args.cases else None
        manifest(cases)
        if cases is not None and args.database:
            if not args.database.exists():
                os.close(
                    os.open(args.database, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                )
            if (
                args.database.stat().st_mode & 0o077
                or args.database.stat().st_uid != os.getuid()
            ):
                raise ValueError("private calibration database required")
        native = bounded_file(args.native) if args.native else None
        payload: dict[str, Any]
        with Store(args.database or ":memory:") as store:
            if args.action == "calibrate":
                payload = calibrate(store, cases=cases)
                payload["pricing"] = pricing()
                payload["sources"] = source_hashes()
                code = 0
            elif args.action == "preflight":
                payload = readiness(freeze(store, cases=cases), native)
                if args.meter:
                    revision = LangfuseMeter(args.meter, args.meter_sha256).verify()
                    inspect_sample(args.sample)
                    payload["meter"] = {
                        "worker": 1,
                        "status": "wrapper_and_synthetic_example_verified",
                        "wrapper_sha256": revision,
                        "submissions": 0,
                        "sample_environment": "nd-api-synthetic",
                        "required_environment": "nd-api-evaluation",
                        "live_readback": "not_run",
                    }
                code = 2
            else:
                if native is None:
                    raise ValueError("native report required")
                payload = audit(
                    freeze(store, cases=cases),
                    bounded_file(args.receipts, 262144),
                    native,
                )
                code = 0 if payload["matched"] else 2
        result = json.dumps(payload, indent=2, sort_keys=True, allow_nan=False) + "\n"
        if args.output:
            with os.fdopen(
                os.open(args.output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w"
            ) as out:
                out.write(result)
        else:
            sys.stdout.write(result)
        return code
    except (ValueError, OSError, sqlite3.Error, ev.Halt):
        print(
            "F14 blocked. Check locked inputs, evidence and output paths.",
            file=sys.stderr,
        )
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
