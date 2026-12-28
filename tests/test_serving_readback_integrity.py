"""Readback is observation, not authority to rewrite another activation."""

import importlib
import json
import socket
import sqlite3
import subprocess
import sys
import unittest
from contextlib import closing
from hashlib import sha256
from pathlib import Path
from typing import Any, cast
from unittest.mock import patch

from refinery import serving
from refinery.storage import VERSION

fixtures = importlib.import_module("test_durable")
ROOT = Path(__file__).resolve().parents[1]


class ReadbackIntegrityTests(unittest.TestCase):
    setUp: Any = fixtures.DurableBase.setUp
    candidate: Any = fixtures.ServingTests.candidate
    adapter: Any = fixtures.ServingTests.adapter
    store: Any
    directory: Path

    def pending(self) -> tuple[Any, Any, dict[str, Any]]:
        registry, key, approval = self.candidate()
        adapter = self.adapter()
        registry.begin(VERSION, "activation", key, approval, expected_generation=0)
        expected = {
            "activation_id": "activation",
            "generation": 1,
            "candidate_sha256": approval.candidate_sha256,
        }
        return registry, adapter, expected

    def claim_without_loading(self, registry: Any, adapter: Any) -> None:
        def stop(point: str) -> None:
            if point == "before_candidate_load":
                raise KeyboardInterrupt()

        with self.assertRaises(KeyboardInterrupt):
            registry.load(VERSION, "activation", adapter, checkpoint=stop)

    def observe(self, registry: Any, value: Any, *, rejected: bool = False) -> str:
        class ReadOnly:
            def load(self, *args: Any) -> None:
                raise AssertionError("reconciliation must not load")

            def readback(self, environment: str) -> Any:
                if environment != "local":
                    raise AssertionError("wrong target requested")
                return value

        with patch.object(
            socket, "socket", side_effect=AssertionError("network forbidden")
        ) as network:
            result = (
                registry._reconcile(VERSION, "activation", ReadOnly(), rejected=True)
                if rejected
                else registry.reconcile(VERSION, "activation", ReadOnly())
            )
            network.assert_not_called()
        return cast(str, result)

    def test_foreign_equality_and_boolean_generation_never_activate(self) -> None:
        registry, adapter, expected = self.pending()
        self.claim_without_loading(registry, adapter)

        class Foreign:
            def __eq__(self, other: Any) -> bool:
                raise AssertionError("foreign equality invoked")

        for value in (
            Foreign(),
            {**expected, "generation": True},
            {**expected, "generation": 1.0},
            {**expected, "activation_id": Foreign()},
            {**expected, "candidate_sha256": Foreign()},
            {**expected, "activation_id": "other-target-activation"},
            {**expected, "candidate_sha256": "0" * 64},
            {**expected, "environment": "other-target"},
        ):
            with self.subTest(value=type(value).__name__):
                self.assertEqual(self.observe(registry, value), "unknown")
                self.assertIsNone(registry.state("local")["active"])
        self.assertEqual(
            adapter.db.execute("SELECT count(*) FROM calls").fetchone()[0], 0
        )
        self.assertIsNone(adapter.readback("local"))

    def test_readback_callback_mutation_cannot_commit_stale_observation(self) -> None:
        registry, adapter, expected = self.pending()
        self.claim_without_loading(registry, adapter)
        for sql in (
            "UPDATE environments SET generation=2 WHERE identity='local'",
            "UPDATE activations SET generation=2 WHERE identity='activation'",
            "UPDATE activations SET state='intent' WHERE identity='activation'",
        ):
            with self.subTest(sql=sql):

                class Mutating:
                    def readback(inner, environment: str) -> Any:
                        self.store.db.execute(sql)
                        return expected

                with self.assertRaisesRegex(ValueError, "changed during readback"):
                    registry.reconcile(VERSION, "activation", Mutating())
                self.assertIsNone(registry.state("local")["active"])
                self.store.db.execute("UPDATE environments SET generation=1")
                self.store.db.execute(
                    "UPDATE activations SET generation=1,state='unknown'"
                )
        self.assertEqual(
            adapter.db.execute("SELECT count(*) FROM calls").fetchone()[0], 0
        )

    def test_rejection_requires_exact_previous_activation_not_only_digest(self) -> None:
        registry, first, grant = self.candidate()
        adapter = self.adapter()
        registry.begin(VERSION, "first", first, grant, expected_generation=0)
        self.assertEqual(registry.load(VERSION, "first", adapter), "active")
        prior = adapter.readback("local")
        _, second, approval = self.candidate("two")
        registry.begin(VERSION, "activation", second, approval, expected_generation=1)
        self.claim_without_loading(registry, adapter)
        for value in (
            {"candidate_sha256": prior["candidate_sha256"]},
            {**prior, "activation_id": "foreign"},
            {**prior, "generation": True},
            {**prior, "generation": 0},
            {**prior, "extra": "untrusted"},
        ):
            self.assertEqual(self.observe(registry, value, rejected=True), "unknown")
            self.assertEqual(registry.state("local")["pending"], "activation")
        self.assertEqual(self.observe(registry, prior, rejected=True), "failed")
        self.assertEqual(registry.state("local")["active"], first)
        self.assertEqual(adapter.predict("local", "hello")["output"], "answerone")
        self.assertEqual(
            adapter.db.execute("SELECT count(*) FROM calls").fetchone()[0], 1
        )

    def test_lost_ack_fresh_process_reconciles_exact_bytes_without_reload(self) -> None:
        registry, adapter, _ = self.pending()

        def stop(point: str) -> None:
            if point == "after_candidate_load":
                raise KeyboardInterrupt()

        with self.assertRaises(KeyboardInterrupt):
            registry.load(VERSION, "activation", adapter, checkpoint=stop)
        code = """
import json, socket, sys
from pathlib import Path
from unittest.mock import patch
from refinery.serving import Registry, LocalServing
from refinery.storage import Store, VERSION
root = Path(sys.argv[1])
with Store(root/'refinery.sqlite') as store:
 adapter = LocalServing(root/'serving.sqlite')
 try:
  with patch.object(socket, 'socket', side_effect=AssertionError('network forbidden')) as network:
   with patch.object(adapter, 'load', side_effect=AssertionError('reload forbidden')) as load:
    state = Registry(store).load(VERSION, 'activation', adapter)
    output = adapter.predict('local', 'hello')
    count = adapter.db.execute('SELECT count(*) FROM calls').fetchone()[0]
    load.assert_not_called(); network.assert_not_called()
    print(json.dumps({'state':state,'output':output,'calls':count}))
 finally: adapter.close()
"""
        result = subprocess.run(
            [sys.executable, "-O", "-c", code, str(self.directory)],
            cwd=ROOT,
            text=True,
            capture_output=True,
            timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        receipt = json.loads(result.stdout)
        self.assertEqual(
            receipt,
            {
                "state": "active",
                "calls": 1,
                "output": adapter.predict("local", "hello"),
            },
        )
        self.assertEqual(receipt["output"]["output"], "answerone")

    def test_restart_matching_prediction_attribution(self) -> None:
        self.check_restart_attribution(case="matching")

    def test_restart_conflicting_prediction_attribution(self) -> None:
        self.check_restart_attribution(case="conflict")

    def test_restart_missing_prediction_attribution(self) -> None:
        self.check_restart_attribution(case="missing")

    def test_restart_wrong_output_with_matching_digest(self) -> None:
        self.check_restart_attribution(case="wrong_output")

    def test_restart_generation_changes_during_prediction(self) -> None:
        self.check_restart_attribution(case="generation_drift")

    def test_local_recovery_requires_unknown_state_and_exact_adapter(self) -> None:
        registry, adapter, _ = self.pending()
        with patch.object(adapter, "readback", wraps=adapter.readback) as observe:
            with self.assertRaisesRegex(ValueError, "unknown local load"):
                registry.reconcile_local_prediction(VERSION, "activation", adapter)
            observe.assert_not_called()
        self.claim_without_loading(registry, adapter)
        with self.assertRaisesRegex(ValueError, "unknown local load"):
            registry.reconcile_local_prediction(VERSION, "activation", object())
        with patch.object(adapter, "predict", wraps=adapter.predict) as predict:
            self.assertEqual(
                registry.reconcile_local_prediction(VERSION, "activation", adapter),
                "unknown",
            )
            predict.assert_not_called()
        self.assertEqual(registry.state("local")["pending"], "activation")

    def test_local_load_and_replay_cannot_skip_output_check(self) -> None:
        registry, adapter, expected = self.pending()
        wrong = {"candidate_sha256": expected["candidate_sha256"], "output": "wrong"}
        with patch.object(adapter, "predict", return_value=wrong):
            self.assertEqual(registry.load(VERSION, "activation", adapter), "unknown")
        with patch.object(adapter, "load", wraps=adapter.load) as reload:
            for value in (
                wrong,
                {**wrong, "output": "answerone", "extra": "untrusted"},
                {**wrong, "output": True},
                {**wrong, "candidate_sha256": None},
                OSError("private-canary"),
            ):
                with (
                    self.subTest(receipt=type(value).__name__),
                    patch.object(adapter, "predict", side_effect=[value]),
                ):
                    self.assertEqual(
                        registry.reconcile(VERSION, "activation", adapter), "unknown"
                    )
                    self.assertEqual(registry.state("local")["pending"], "activation")
                    self.assertIsNone(registry.state("local")["active"])
            with patch.object(adapter, "predict", side_effect=KeyboardInterrupt):
                with self.assertRaises(KeyboardInterrupt):
                    registry.load(VERSION, "activation", adapter)
            self.assertEqual(registry.state("local")["pending"], "activation")
            self.assertEqual(registry.load(VERSION, "activation", adapter), "active")
            reload.assert_not_called()
        self.assertEqual(
            adapter.db.execute("SELECT count(*) FROM calls").fetchone(), (1,)
        )
        with self.assertRaisesRegex(ValueError, "unknown local load"):
            registry.reconcile_local_prediction(VERSION, "activation", adapter)

    def test_prediction_cannot_substitute_approval_before_settlement(self) -> None:
        registry, adapter, _ = self.pending()
        predict = adapter.predict

        def change_approval(environment: str, text: str) -> Any:
            self.store.db.execute(
                "UPDATE activations SET approval=? WHERE identity='activation'",
                ("0" * 64,),
            )
            return predict(environment, text)

        with (
            patch.object(adapter, "predict", side_effect=change_approval),
            self.assertRaisesRegex(ValueError, "changed during readback"),
        ):
            registry.load(VERSION, "activation", adapter)
        self.assertEqual(registry.state("local")["pending"], "activation")
        self.assertEqual(
            adapter.db.execute("SELECT count(*) FROM calls").fetchone(), (1,)
        )
        # Reopening must not adopt a now-unbound approval either.
        with self.assertRaises(ValueError):
            registry.reconcile_local_prediction(VERSION, "activation", adapter)

    def check_restart_attribution(self, *, case: str) -> None:
        registry, adapter, expected = self.pending()

        def stop(point: str) -> None:
            if point == "after_candidate_load":
                raise KeyboardInterrupt()

        with self.assertRaises(KeyboardInterrupt):
            registry.load(VERSION, "activation", adapter, checkpoint=stop)
        pending = registry.state("local")
        self.assertEqual(
            pending, {"generation": 1, "active": None, "pending": "activation"}
        )
        # Reopen both stores in a fresh interpreter. Vary one observation at a time.
        code = """
import json
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
from refinery.serving import Registry, LocalServing
from refinery.storage import Store, VERSION

root = Path(sys.argv[1])
with Store(root / "refinery.sqlite") as store, closing(LocalServing(root / "serving.sqlite")) as adapter:
    registry = Registry(store)
    routes = []
    readback = adapter.readback

    def observe(environment):
        routes.append(readback(environment))
        return routes[-1]

    predict = adapter.predict
    samples = []

    def sample(environment, text):
        actual = predict(environment, text)
        receipt = dict(actual)
        if CASE == "conflict":
            receipt["candidate_sha256"] = "0" * 64
        elif CASE == "missing":
            receipt.pop("candidate_sha256")
        elif CASE == "wrong_output":
            receipt["output"] = actual["output"] + "!"
        elif CASE == "generation_drift":
            # Advance only the disposable loader generation before returning
            # the unchanged prediction, between the two real routing reads.
            adapter.db.execute(
                "UPDATE active SET generation=generation+1 WHERE environment=?",
                (environment,),
            )
        samples.append((actual, receipt))
        return receipt

    with (
        patch.object(adapter, "predict", side_effect=sample),
        patch.object(adapter, "readback", side_effect=observe),
        patch.object(adapter, "load", side_effect=AssertionError("reload")) as reload,
    ):
        result = registry.reconcile_local_prediction(VERSION, "activation", adapter)
        reload.assert_not_called()
    stored = store.db.execute(
        "SELECT state FROM activations WHERE identity=?", ("activation",)
    ).fetchone()[0]
    calls = adapter.db.execute("SELECT count(*) FROM calls").fetchone()[0]
    print(json.dumps([samples, routes, result, stored, registry.state("local"), calls]))
"""
        child = fixtures.child("CASE = " + repr(case) + "\n" + code, self.directory)
        samples, routes, result, stored, state, calls = json.loads(child.stdout)
        [(actual, observed)] = samples
        self.assertEqual(calls, 1)
        after = dict(expected)
        if case == "generation_drift":
            after["generation"] += 1
        self.assertEqual(routes, [expected, after])
        self.assertEqual(stored, result)
        self.assertEqual(actual["candidate_sha256"], expected["candidate_sha256"])
        if case == "wrong_output":
            self.assertNotEqual(observed["output"], actual["output"])
            self.assertEqual(observed["candidate_sha256"], expected["candidate_sha256"])
        else:
            self.assertEqual(observed["output"], actual["output"])
            self.assertEqual(observed != actual, case in {"conflict", "missing"})
        if case != "matching":
            self.assertEqual((result, state), ("unknown", pending))
        else:
            self.assertEqual(result, "active")
            self.assertIsNone(state["pending"])
            self.assertIsNotNone(state["active"])

    def test_missing_candidate_and_rollback_readbacks_preserve_unknown(self) -> None:
        registry, first, first_approval = self.candidate()
        _, second, second_approval = self.candidate("two")
        adapter = self.adapter()
        registry.begin(VERSION, "first", first, first_approval, expected_generation=0)
        self.assertEqual(registry.load(VERSION, "first", adapter), "active")
        registry.begin(
            VERSION, "second", second, second_approval, expected_generation=1
        )
        expected_calls = [("first", first_approval.candidate_sha256)]

        for activation, generation, key, previous, output in (
            ("second", 2, second, first, "answertwo"),
            ("rollback", 3, first, second, "answerone"),
        ):
            with self.subTest(activation=activation):
                if activation == "rollback":
                    registry.rollback(
                        VERSION, activation, "local", expected_generation=2
                    )
                expected = self.store.get("candidate", key)
                expected_digest = sha256(expected["content"]).hexdigest()
                expected_calls.append((activation, expected_digest))
                with patch.object(adapter, "readback", return_value=None):
                    self.assertEqual(
                        registry.load(VERSION, activation, adapter), "unknown"
                    )
                    self.assertEqual(
                        registry.load(VERSION, activation, adapter), "unknown"
                    )
                    self.assertEqual(
                        registry.state("local"),
                        {
                            "generation": generation,
                            "active": previous,
                            "pending": activation,
                        },
                    )
                with patch.object(
                    adapter, "load", side_effect=AssertionError("duplicate load")
                ) as forbidden:
                    self.assertEqual(
                        registry.reconcile(VERSION, activation, adapter), "active"
                    )
                    forbidden.assert_not_called()
                # The loader has a separate database. Observe its bytes and
                # effect log directly, independent of the registry's report.
                with closing(sqlite3.connect(self.directory / "serving.sqlite")) as db:
                    row = db.execute(
                        "SELECT activation,generation,digest,content FROM active "
                        "WHERE environment='local'"
                    ).fetchone()
                    self.assertEqual(
                        row,
                        (activation, generation, expected_digest, expected["content"]),
                    )
                    self.assertEqual(
                        db.execute(
                            "SELECT activation,digest FROM calls ORDER BY rowid"
                        ).fetchall(),
                        expected_calls,
                    )
                self.assertEqual(registry.state("local")["active"], key)
                self.assertEqual(
                    adapter.predict("local", "hello"),
                    {"output": output, "candidate_sha256": expected_digest},
                )

    def test_unclaimed_intent_cannot_adopt_matching_loaded_bytes(self) -> None:
        registry, adapter, expected = self.pending()
        candidate_key = self.store.db.execute(
            "SELECT candidate FROM activations WHERE identity='activation'"
        ).fetchone()[0]
        candidate = self.store.get("candidate", candidate_key)
        adapter.load(
            "activation",
            "local",
            1,
            expected["candidate_sha256"],
            candidate["content"],
            None,
        )
        self.assertEqual(adapter.readback("local"), expected)
        with patch.object(adapter, "readback", wraps=adapter.readback) as readback:
            self.assertEqual(
                registry.reconcile(VERSION, "activation", adapter), "intent"
            )
            readback.assert_not_called()
        self.assertEqual(
            registry.state("local"),
            {
                "generation": 1,
                "active": None,
                "pending": "activation",
            },
        )
        self.assertEqual(
            adapter.db.execute("SELECT count(*) FROM calls").fetchone()[0], 1
        )

    def test_caller_rejection_cannot_release_claimed_reservation(self) -> None:
        registry, adapter, _ = self.pending()
        self.claim_without_loading(registry, adapter)
        self.assertIsNone(adapter.readback("local"))
        with patch.object(adapter, "readback", wraps=adapter.readback) as readback:
            with self.assertRaisesRegex(ValueError, "dispatching load"):
                registry.reconcile(VERSION, "activation", adapter, rejected=True)
            readback.assert_not_called()
        self.assertEqual(registry.reconcile(VERSION, "activation", adapter), "unknown")
        self.assertEqual(registry.state("local")["pending"], "activation")
        self.assertIsNone(registry.state("local")["active"])
        self.assertEqual(
            adapter.db.execute("SELECT count(*) FROM calls").fetchone()[0], 0
        )

    def test_removed_strict_readback_guard_is_detected(self) -> None:
        with patch.object(
            serving,
            "_readback_matches",
            lambda observed, expected: observed == expected,
        ):
            result = unittest.TestResult()
            ReadbackIntegrityTests(
                "test_foreign_equality_and_boolean_generation_never_activate"
            ).run(result)
        self.assertTrue(
            result.errors or result.failures,
            "loose equality escaped negative regression",
        )


if __name__ == "__main__":
    unittest.main()
