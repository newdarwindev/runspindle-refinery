"""Structural controls only. No claims about Docker, DSPy or independent acceptance."""

from __future__ import annotations

import json
import socket
import subprocess
import tempfile
import unittest
from pathlib import Path
from typing import Any, Callable
from unittest.mock import patch

from refinery import gepa_runtime
from refinery.f14_quality import Record
from tests.f14_support import component_evidence, fixture_seal, sha
from tools import f14_native, offline_gepa


class NativeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.record = component_evidence()

    def test_both_repetitions_and_exact_sources_are_mandatory(self) -> None:
        data = json.loads(self.record)
        f14_native.validate_report(data)
        self.assertIn("tools/f14_quality.py", data["sources"])
        self.assertIn("refinery/f14_meter.py", data["sources"])
        for invalid in (
            dict(data, network_attempts=True),
            dict(data, network_attempts=1),
            dict(data, live_accepted=True),
            dict(data, adoption_sha256=sha("other")),
            dict(data, runs=[data["runs"][0]]),
            dict(data, runs=[data["runs"][0], {}]),
            dict(data, sources={}),
        ):
            with self.assertRaisesRegex(ValueError, "invalid F14"):
                f14_native.validate_report(invalid)

    def test_matching_mutated_repetitions_fail_reconstructed_lineage(self) -> None:
        mutations: tuple[Callable[[Record], Any], ...] = (
            lambda r: r.update(runtime_sha256=sha("different")),
            lambda r: r.update(compiled=r["compiled"] + " "),
            lambda r: r.update(promotion="approved"),
            lambda r: r.update(live_provider_calls=1),
            lambda r: r["measurement"].update(report_sha256=sha("changed")),
            lambda r: r["measurement"].update(candidate_sha256=sha("changed")),
            lambda r: r["measurement"]["cohort"].update(heldout_cases=[]),
            lambda r: r["synthetic_ledger"].update(calls=14),
            lambda r: r["compile_attempts"][0]["request"].update(output_id="D01"),
            lambda r: r["compile_attempts"][2]["request"].update(stage="optimization"),
            lambda r: r["evaluation_attempts"][0]["request"].update(attempt=True),
            lambda r: r["evaluation_attempts"][0].update(safety=1),
            lambda r: r["evaluation_attempts"][0].update(tokens=None),
            lambda r: r["quality"].update(delta=0.9),
            lambda r: r["trace"][0].update(answer_sha256=sha("other")),
        )
        for index, mutation in enumerate(mutations):
            data = json.loads(self.record)
            for run in data["runs"]:
                mutation(run)
            with self.subTest(index=index), self.assertRaises(ValueError):
                f14_native.validate_report(data)

    def test_native_observer_rejects_any_network_attempt_even_when_swallowed(
        self,
    ) -> None:
        value: Record = json.loads(self.record)["runs"][0]

        def attempt(*, cases: bytes | None = None) -> Record:
            with self.assertRaisesRegex(ValueError, "network denied"):
                socket.create_connection(("invalid.invalid", 1))
            return value

        with patch.object(f14_native, "once", side_effect=attempt):
            with self.assertRaisesRegex(ValueError, "invalid F14"):
                f14_native.run()
        with patch.object(f14_native, "once", return_value=value) as run:
            self.assertEqual(f14_native.run(), json.loads(self.record))
            self.assertEqual(run.call_count, 2)

    def test_offline_launcher_keeps_isolation_and_confirms_cleanup(self) -> None:
        commands: list[list[str]] = []

        def local(argv: list[str], timeout: int) -> subprocess.CompletedProcess[str]:
            commands.append(argv)
            output = {"image": "[]", "run": self.record.decode(), "rm": "", "ps": ""}[
                argv[1]
            ]
            return subprocess.CompletedProcess(argv, 0, output, "")

        with (
            patch.object(gepa_runtime, "verify_prepared") as deps,
            patch.object(gepa_runtime, "verify_image") as image,
            patch.object(offline_gepa, "bounded", side_effect=local),
        ):
            value = offline_gepa.execute("/unused-fixture", suite="f14")
        deps.assert_called_once_with(Path("/unused-fixture"))
        image.assert_called_once_with([])
        self.assertEqual(value, json.loads(self.record))
        self.assertEqual([cmd[1] for cmd in commands], ["image", "run", "rm", "ps"])
        argv = commands[1]
        self.assertEqual(
            argv[-3:],
            [gepa_runtime.IMAGE, "/usr/local/bin/python3.13", "tools/f14_native.py"],
        )
        for flag, selection in (
            ("--network", "none"),
            ("--pull", "never"),
            ("--platform", "linux/arm64"),
            ("--security-opt", "no-new-privileges"),
            ("--cap-drop", "ALL"),
            ("--pids-limit", "256"),
            ("--memory", "1536m"),
            ("--cpus", "2"),
        ):
            self.assertEqual(argv[argv.index(flag) + 1], selection)
        self.assertIn("--read-only", argv)
        self.assertIn("/unused-fixture:/deps:ro", argv)
        self.assertTrue(
            all(
                "=" not in arg
                or arg.split("=")[0]
                in {
                    "PYTHONPATH",
                    "PYTHONDONTWRITEBYTECODE",
                    "PYTHONHASHSEED",
                    "HOME",
                    "DSPY_CACHEDIR",
                    "HF_HUB_OFFLINE",
                    "LITELLM_LOCAL_MODEL_COST_MAP",
                    "PATH",
                    "LC_ALL",
                    "TZ",
                    "/tmp:rw,nosuid,size",
                }
                for arg in argv
            )
        )
        name = argv[argv.index("--name") + 1]
        self.assertEqual(commands[2][-1], name)
        self.assertIn("name=^/" + name + "$", commands[3])

    def test_sealed_bytes_checked_before_and_after_read_only_mount(self) -> None:
        with tempfile.TemporaryDirectory() as td, fixture_seal() as raw:
            path = (Path(td) / "input.json").resolve()
            path.write_bytes(b"{}")
            with patch.object(offline_gepa, "bounded") as executor:
                for suite in ("f14", "durable"):
                    with self.assertRaises(ValueError):
                        offline_gepa.execute("/unused", suite=suite, cases=str(path))
                executor.assert_not_called()
            report = component_evidence(raw)
            for changed in (False, True):
                path.write_bytes(raw)

                def local(
                    argv: list[str], timeout: int
                ) -> subprocess.CompletedProcess[str]:
                    if argv[1] == "run":
                        self.assertIn(str(path) + ":/f14-cases.json:ro", argv)
                        self.assertEqual(argv[-2:], ["--cases", "/f14-cases.json"])
                        if changed:
                            path.write_bytes(raw + b" ")
                    output = {
                        "image": "[]",
                        "run": report.decode(),
                        "rm": "",
                        "ps": "",
                    }[argv[1]]
                    return subprocess.CompletedProcess(argv, 0, output, "")

                with (
                    patch.object(gepa_runtime, "verify_prepared"),
                    patch.object(gepa_runtime, "verify_image"),
                    patch.object(offline_gepa, "bounded", side_effect=local),
                ):
                    if changed:
                        with self.assertRaisesRegex(ValueError, "cases changed"):
                            offline_gepa.execute(
                                "/unused", suite="f14", cases=str(path)
                            )
                    else:
                        self.assertEqual(
                            offline_gepa.execute(
                                "/unused", suite="f14", cases=str(path)
                            ),
                            json.loads(report),
                        )

    def test_failed_image_or_cleanup_does_not_return_evidence(self) -> None:
        def local(argv: list[str], timeout: int) -> subprocess.CompletedProcess[str]:
            output = {
                "image": "[]",
                "run": self.record.decode(),
                "rm": "",
                "ps": "still-present",
            }[argv[1]]
            return subprocess.CompletedProcess(argv, 0, output, "")

        with (
            patch.object(gepa_runtime, "verify_prepared"),
            patch.object(offline_gepa, "bounded", side_effect=local),
        ):
            with self.assertRaises(ValueError):
                offline_gepa.execute("/unused-fixture", suite="f14")
            with (
                patch.object(gepa_runtime, "verify_image"),
                self.assertRaisesRegex(RuntimeError, "absence"),
            ):
                offline_gepa.execute("/unused-fixture", suite="f14")
        with patch.object(offline_gepa, "bounded") as command:
            with self.assertRaises(ValueError):
                offline_gepa.execute("/unused-fixture", suite="f14", case="unrelated")
            command.assert_not_called()
