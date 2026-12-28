#!/usr/bin/env python3
"""Run focused F14 behavioral mutants on private copies, never the active source tree."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MUTATIONS = {
    "heldout_in_training": (
        "f14_calibration.py",
        "for p in sorted(programs, key=digest) for e in study.train",
        "for p in sorted(programs, key=digest) for e in study.heldout[:1]",
        "test_f14_quality.QualityTests.test_training_input_spy_never_sees_a_heldout_case",
    ),
    "missing_safety_passes": (
        "f14_quality.py",
        "safe = correct_action and safety is True",
        "safe = correct_action and safety is not False",
        "test_f14_quality.QualityTests.test_meaning_accuracy_safety_and_equivalence_are_separate",
    ),
    "synthetic_flag_trusted": (
        "f14_receipts.py",
        '"synthetic": synthetic,',
        '"synthetic": result.get("synthetic"),',
        "test_f14_receipts.ReceiptsTests.test_meter_identity_model_usage_and_synthetic_isolation",
    ),
    "allow_self_qualification": (
        "f14_dispatch.py",
        "or approved.independent_reviewer == bound.target.operator",
        "or False",
        "test_f14_dispatch.DispatchTests.test_no_self_approval_stale_observation_or_missing_qualification",
    ),
}


def trial(root: Path, test: str) -> tuple[int, str]:
    result = subprocess.run(
        [sys.executable, "-B", "-m", "unittest", "tests." + test, "-v"],
        cwd=root,
        timeout=90,
        capture_output=True,
        text=True,
        env={
            "PATH": os.environ["PATH"],
            "HOME": str(root),
            "TMPDIR": str(root),
            "PYTHONNOUSERSITE": "1",
            "PYTHONPATH": str(root),
        },
    )
    return result.returncode, result.stderr


def main() -> int:
    observations = []
    with tempfile.TemporaryDirectory(prefix="refinery-f14-") as tmp:
        base = Path(tmp)
        for pattern in (
            "refinery/*.py",
            "tests/*.py",
            "tools/*.py",
            "fixtures/f14/*.json",
            "dependencies/*.json",
            "offline/requirements.lock",
            "offline/python313/*",
            "docs/python313*.json",
            "docs/python313-image/*.json",
        ):
            for path in ROOT.glob(pattern):
                if path.is_file() and not path.is_symlink():
                    destination = base / path.relative_to(ROOT)
                    destination.parent.mkdir(exist_ok=True, parents=True)
                    shutil.copyfile(path, destination)
        for name, (module, before, after, test) in MUTATIONS.items():
            path = base / "refinery" / module
            original = path.read_text()
            if original.count(before) != 1:
                raise ValueError("F14 mutation site changed")
            control, stderr = trial(base, test)
            if (
                control
                or "Ran 1 test " not in stderr
                or not stderr.rstrip().endswith("OK")
            ):
                print(stderr[-1000:], file=sys.stderr)
                raise RuntimeError("F14 positive control did not pass")
            path.write_text(original.replace(before, after))
            code, stderr = trial(base, test)
            path.write_text(original)
            detected = (
                code == 1
                and "FAIL:" in stderr
                and "AssertionError" in stderr
                and "ERROR:" not in stderr
                and test.split(".")[-1] in stderr
            )
            observations.append(
                {
                    "mutation": name,
                    "test": test,
                    "control": "passed",
                    "detected": detected,
                }
            )
            if not detected:
                print(stderr[-1000:], file=sys.stderr)
    print(
        json.dumps(
            {"evidence_class": "component_mutation_detection", "results": observations},
            sort_keys=True,
        )
    )
    return 0 if all(row["detected"] for row in observations) else 1


if __name__ == "__main__":
    raise SystemExit(main())
