"""Check duration reporting without changing worker results."""

from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tools import hygiene, partition_validation
from tools import parallel_unittest as runner


class ParallelUnittestTimingTests(unittest.TestCase):
    def test_worker_preserves_success_and_failure_results(self) -> None:
        for result in (("test_demo", 2, 1, ""), ("test_demo", 0, 0, "failed")):
            with (
                patch.object(runner, "run_module", return_value=result) as run,
                patch.object(runner.time, "monotonic", side_effect=[10, 12.5]),
            ):
                self.assertEqual(runner.timed_module("test_demo", 2), (result, 2.5))
                run.assert_called_once_with("test_demo", 2)

    def test_real_discovery_subprocess_and_exit_codes(self) -> None:
        for succeeds in (True, False):
            with self.subTest(succeeds=succeeds), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                tests = root / "tests"
                tests.mkdir()
                (tests / "test_refinery_timing_fixture.py").write_text(
                    "import unittest\nclass Case(unittest.TestCase):\n"
                    f"    def test_fixture(self):\n        self.assertTrue({succeeds})\n"
                )
                tools = root / "tools"
                tools.mkdir()
                script = tools / "parallel_unittest.py"
                shutil.copyfile(runner.__file__, script)
                result = subprocess.run(
                    [sys.executable, str(script), "--workers", "2"],
                    capture_output=True,
                    text=True,
                    timeout=15,
                    check=False,
                )
                self.assertEqual(result.returncode, 0 if succeeds else 1)
                self.assertRegex(
                    result.stdout,
                    r"test_refinery_timing_fixture: [01]/1 tests wall_s=\d+\.\d{3}",
                )
                if succeeds:
                    self.assertIn("Ran 1 tests", result.stdout)
                    self.assertEqual(result.stderr, "")
                    fake = (
                        "test_refinery_timing_fixture/CANARY: 1/1 tests wall_s=1.000\n"
                        "test_nonexistent: 1/1 tests wall_s=5.000\n"
                    )
                    modules = hygiene.suite_module_timings(root, result.stdout + fake)
                    self.assertEqual(set(modules), {"test_refinery_timing_fixture"})
                    check = {
                        "id": "python-tests",
                        "wall_seconds": 1.0,
                        "child_cpu_seconds": 0.5,
                        "suite_module_timings": {**modules, "test_bad/CANARY": 2.0},
                    }
                    timing = list(partition_validation.component_timings([check]))
                    self.assertEqual(len(timing), 2)
                    self.assertRegex(
                        timing[1],
                        r"component_test_timing module=test_refinery_timing_fixture"
                        r" wall_s=\d+\.\d{3}",
                    )
                else:
                    self.assertIn(
                        "FAILED: 0/1 discovered tests completed", result.stderr
                    )
