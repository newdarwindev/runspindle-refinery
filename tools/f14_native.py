"""Opt-in F14 GEPA/SQLite runs under the existing sealed ARM64 launcher."""

from __future__ import annotations

import argparse
import contextlib
import importlib
import json
import socket
import sys
import tempfile
from dataclasses import asdict
from pathlib import Path
from typing import Any
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from refinery import evaluation as ev  # noqa: E402
from refinery import gepa_codec, gepa_measurements, gepa_runtime  # noqa: E402
from refinery.dspy_optimizer import canonical  # noqa: E402
from refinery.f14_calibration import (  # noqa: E402
    _pairs,
    _read_scores,
    native,
    native_session,
)
from refinery.f14_quality import ARMS, Record, freeze  # noqa: E402
from refinery.lineage import digest  # noqa: E402
from refinery.storage import Store, pack  # noqa: E402
from refinery.tether_dependency import bounded_file  # noqa: E402
from tools.test_gepa_reflection import (  # noqa: E402
    STAGES,
    BoundedLog,
    observe_completion,
    require,
)
from tools.test_gepa_reflection import source_hashes as base_sources  # noqa: E402


def source_hashes() -> dict[str, str]:
    paths = (
        "tools/f14_native.py",
        "tools/f14_quality.py",
        "tools/offline_dspy.py",
        "fixtures/f14/handoffs.json",
        "fixtures/f14/rubric.json",
    )
    return {
        **base_sources(),
        **{p: digest(gepa_runtime.source_bytes(p)) for p in paths},
    }


def _attempt(row: Record) -> ev.Attempt:
    attempt = ev.Attempt(**{**row, "request": ev.Request(**row["request"])})
    require(
        attempt.outcome == "completed"
        and attempt.safety is True
        and all(
            type(value) is int
            for value in (
                attempt.request.attempt,
                attempt.tokens,
                attempt.cost_microunits,
                attempt.latency_ms,
            )
        ),
        "F14 attempt fields changed",
    )
    return attempt


def _verify_run(result: Record, *, cases: bytes | None = None) -> None:
    """Recompute the script, candidate linkage, report digest, paired rows and ledger."""
    with Store(":memory:") as store:
        study = freeze(store, cases=cases)
        owner = native_session(store, study)
        prefix = tuple(_attempt(a) for a in result["compile_attempts"])
        attempts = tuple(_attempt(a) for a in result["evaluation_attempts"])
        require([a.request.stage for a in prefix] == STAGES, "F14 compilation changed")
        owner.verify_script(prefix + attempts)
        candidate = result["compiled"].encode()
        sha = digest(candidate)
        require(
            gepa_codec.decode(
                candidate, sha, study.dataset, study.split, owner.config, prefix
            )
            == study.instruction,
            "F14 compiled instruction changed",
        )
        baseline = gepa_codec.baseline_artifact()
        quality, trace = _read_scores(study, attempts, _pairs(study), (baseline, sha))
        predictions = tuple(
            (
                a.request.stage,
                a.request.output_id,
                a.request.output_revision,
                str(a.content_sha256),
            )
            for a in attempts
        )
        totals = {
            "calls": 15,
            "tokens": sum(r.tokens for r in owner.provider.script),
            "cost_microunits": sum(r.cost_microunits for r in owner.provider.script),
            "elapsed_ms": 15,
            "unresolved_calls": 0,
            "reason": None,
        }
        rows = gepa_measurements.paired_rows(study.heldout, attempts, predictions)
        report = {
            "status": "evaluated",
            "scores": {a: sum(r["correct"] for r in rows[a]) for a in ARMS},
            "attempts": attempts,
            "predictions": predictions,
            "candidate_sha256": sha,
            "usage": totals,
            "quality": "synthetic_exact_match_only",
            "promotion": "not_authorized",
        }
        report_digest = digest(
            pack(
                {
                    "version": owner.lifecycle,
                    "binding_sha256": owner.binding_sha256,
                    "report": report,
                }
            )
        )
        measurement = {
            "version": "runspindle.gepa-heldout-measurement.v2",
            "evidence_class": "offline_scripted_provider",
            "quality": report["quality"],
            "promotion": "not_authorized",
            "binding_sha256": owner.binding_sha256,
            "configuration_sha256": owner.config,
            "split_sha256": study.split.sha256,
            "report_sha256": report_digest,
            "baseline_sha256": baseline,
            "candidate_sha256": sha,
            "rows": rows,
            "cohort": {
                "training_cases": gepa_measurements.case_roster(study.train),
                "heldout_cases": gepa_measurements.case_roster(study.heldout),
            },
        }
        expected = {
            "schema": "refinery.f14.native.v1",
            "evidence_class": "offline_scripted_provider",
            "runtime_sha256": gepa_runtime.source_identity(),
            "cohort": study.identity(),
            "measurement": measurement,
            "quality": quality,
            "trace": trace,
            "synthetic_ledger": totals,
            "compile_attempts": [asdict(a) for a in prefix],
            "evaluation_attempts": [asdict(a) for a in attempts],
            "compiled": candidate.decode(),
            "promotion": "not_authorized",
            "independent_review": None,
            "live_provider_calls": 0,
        }
        require(canonical(result) == canonical(expected), "F14 native readback changed")


def validate_report(report: Record, *, cases: bytes | None = None) -> None:
    """Structural verification only. The independent reviewer authenticates origin."""
    try:
        if (
            type(report) is not dict
            or set(report)
            != {"schema", "sources", "adoption_sha256", "network_attempts", "runs"}
            or (
                report["schema"] != "refinery.f14.repetitions.v1"
                or report["sources"] != source_hashes()
                or report["adoption_sha256"] != gepa_runtime.ADOPTION_SHA256
                or type(report["network_attempts"]) is not int
                or report["network_attempts"] != 0
                or type(report["runs"]) is not list
                or len(report["runs"]) != 2
                or canonical(report["runs"][0]) != canonical(report["runs"][1])
            )
        ):
            raise ValueError("F14 repetition or source mismatch")
        _verify_run(report["runs"][0], cases=cases)
    except (AttributeError, IndexError, KeyError, TypeError, UnicodeError, ValueError):
        raise ValueError("invalid F14 native evidence") from None


def once(*, cases: bytes | None = None) -> Record:
    gepa_runtime.runtime_identity()
    dspy = importlib.import_module("dspy")
    compiler, predict, complete = (
        dspy.GEPA.compile,
        dspy.Predict.forward,
        ev.ScriptedProvider.complete,
    )
    compiled, reflected = [], []
    effects: list[tuple[ev.Request, str | None]] = []

    def compile_call(*args: Any, **kwargs: Any) -> Any:
        result = compiler(*args, **kwargs)
        compiled.append(result.predict.signature.instructions)
        return result

    def predict_call(instance: Any, *args: Any, **kwargs: Any) -> Any:
        result = predict(instance, *args, **kwargs)
        if set(instance.signature.input_fields) == {"evidence"}:
            reflected.append(result.instruction)
        return result

    def observe(instance: Any, request: ev.Request) -> Any:
        return observe_completion(complete, effects, instance, request)

    with (
        tempfile.TemporaryDirectory() as root,
        patch.object(dspy.GEPA, "compile", compile_call),
        patch.object(dspy.Predict, "forward", predict_call),
        patch.object(ev.ScriptedProvider, "complete", observe),
    ):
        path = Path(root) / "run.sqlite"
        with Store(path) as store:
            result = native(store, cases=cases)
        with Store(path) as reopened:
            study = freeze(reopened, cases=cases)
            owner = native_session(reopened, study)
            require(
                compiled == reflected == [study.instruction], "unobserved F14 compiler"
            )
            require(
                owner.measured_heldout(include_cohort=True) == result["measurement"]
                and not owner.provider.calls,
                "F14 replay effects",
            )
        expected = [
            (a["request"], a["content_sha256"])
            for a in result["compile_attempts"] + result["evaluation_attempts"]
        ]
        require(
            [(asdict(r), h) for r, h in effects] == expected,
            "F14 unexpected provider effect",
        )
        return result


def run(*, cases: bytes | None = None) -> Record:
    forbidden = []

    def deny(*_: Any, **__: Any) -> Any:
        forbidden.append(1)
        raise ValueError("F14 native network denied")

    with (
        patch.object(socket, "create_connection", deny),
        patch.object(socket.socket, "connect", deny),
        patch.object(socket.socket, "connect_ex", deny),
        patch.object(socket.socket, "sendto", deny),
        contextlib.redirect_stdout(BoundedLog()),
        contextlib.redirect_stderr(BoundedLog()),
    ):
        sources = source_hashes()
        results = [once(cases=cases), once(cases=cases)]
    report = {
        "schema": "refinery.f14.repetitions.v1",
        "sources": sources,
        "adoption_sha256": gepa_runtime.ADOPTION_SHA256,
        "network_attempts": len(forbidden),
        "runs": results,
    }
    validate_report(report, cases=cases)
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cases", type=Path)
    args = parser.parse_args()
    raw_cases = bounded_file(args.cases, 65536) if args.cases else None
    print(json.dumps(run(cases=raw_cases), sort_keys=True))
