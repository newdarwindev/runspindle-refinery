"""Race two fresh optimizer transports at their last shared SQLite reservation.

One known call first proves the provider observer can see a real scripted effect.
Both competitors then reach the same reservation boundary before either may enter it.
This tests the component transport; no DSPy/GEPA compilation or external provider runs.
"""

from __future__ import annotations

import importlib
import json
import multiprocessing
import os
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from typing import Any
from unittest.mock import patch

from refinery import evaluation as ev
from refinery.dspy_optimizer import Dispatch, case
from refinery.durable_evaluation import SQLiteBudget
from refinery.lineage import digest
from refinery.storage import Store, pack, unpack

LIMITS = ev.Limits(2, 100, 1000, 100)
MAXIMUM = ev.Reservation(5, 5)
ARTIFACT = digest(b"fixture optimizer transport")


def run_worker(root: Path, snapshot: str, owner: str, phase: str, barrier: Any) -> None:
    def deny_network(event: str, _: tuple[Any, ...]) -> None:
        if event.startswith("socket."):
            (root / "forbidden-network").touch()
            raise RuntimeError("network forbidden")

    sys.addaudithook(deny_network)
    with Store(root / "store.sqlite") as store:
        dataset, split = store.lineage(snapshot)
        train = tuple(
            e
            for e in dataset.examples
            if split.partition(e.source.family_id) == "train"
        )
        clock = ev.VirtualClock()
        provider = ev.ScriptedProvider(
            (ev.Completion(train[0].gold, 1, 1, True, 0),), clock=clock
        )
        budget = SQLiteBudget(store, "shared", LIMITS, clock_ms=clock, experiment=owner)
        transport = Dispatch(
            train,
            split,
            stage="optimization",
            artifact_sha256=ARTIFACT,
            provider=provider,
            budget=budget,
            per_call=MAXIMUM,
            check_use=lambda: None,
        )
        reserve = transport.reserve
        complete = provider.complete
        entrants: list[int] = []

        def synchronized_reserve(request: ev.Request) -> Any:
            if barrier is not None:
                entrants.append(barrier.wait(timeout=15))
            return reserve(request)

        def observed_complete(request: ev.Request) -> ev.Completion:
            # Independent append-only observation of every provider entry, even an extra call.
            with closing(sqlite3.connect(root / "effects.sqlite")) as db:
                db.execute("INSERT INTO calls VALUES(?,?)", (owner, pack(request)))
                db.commit()
            return complete(request)

        with (
            patch.object(transport, "reserve", synchronized_reserve),
            patch.object(provider, "complete", observed_complete),
        ):
            try:
                transport.invoke(
                    lambda **_: transport.forward(
                        [{"role": "user", "content": "synthetic"}]
                    ),
                    case(train[0]),
                )
                status = "completed"
            except ev.Halt as error:
                status = str(error)
        record = dict(
            pid=os.getpid(),
            entrants=entrants,
            status=status,
            allowed=sorted(transport.allowed),
            split=split.sha256,
            dataset=split.dataset_sha256,
            script=provider.sha256,
        )
        (root / f"{phase}-{owner}.json").write_text(json.dumps(record))


def workers(
    root: Path, snapshot: str, phase: str, *owners: str
) -> list[dict[str, Any]]:
    ctx = multiprocessing.get_context("spawn")
    barrier = ctx.Barrier(len(owners)) if phase == "race" else None
    started = []
    try:
        for owner in owners:
            proc = ctx.Process(
                target=run_worker, args=(root, snapshot, owner, phase, barrier)
            )
            proc.start()
            started.append(proc)
        for proc in started:
            proc.join(25)
            if proc.exitcode != 0:
                raise AssertionError(
                    f"{phase} worker failed or timed out: {proc.exitcode}"
                )
        return [
            json.loads((root / f"{phase}-{owner}.json").read_bytes())
            for owner in owners
        ]
    finally:
        for proc in started:
            if proc.is_alive():
                proc.kill()
            proc.join(5)
            proc.close()


def records(root: Path) -> tuple[Any, Any, Any]:
    with closing(
        sqlite3.connect((root / "store.sqlite").as_uri() + "?mode=ro", uri=True)
    ) as db:
        accounts = db.execute(
            "SELECT identity,payload FROM budgets ORDER BY identity"
        ).fetchall()
        attempts = db.execute(
            "SELECT experiment,ticket,request,outcome,receipt FROM attempts ORDER BY ticket,experiment"
        ).fetchall()
    with closing(
        sqlite3.connect((root / "effects.sqlite").as_uri() + "?mode=ro", uri=True)
    ) as db:
        effects = db.execute(
            "SELECT owner, request FROM calls ORDER BY rowid"
        ).fetchall()
    return accounts, attempts, effects


class OptimizerProcessBudgetTests(unittest.TestCase):
    def test_final_call_has_one_attributed_reservation_across_processes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            with Store(root / "store.sqlite") as store:
                snapshot, _, _ = importlib.import_module("test_durable").setup(store)
                dataset, split = store.lineage(snapshot)
            with closing(sqlite3.connect(root / "effects.sqlite")) as db:
                db.execute("CREATE TABLE calls(owner TEXT, request BLOB)")
            train = [
                e
                for e in dataset.examples
                if split.partition(e.source.family_id) == "train"
            ]
            heldout = [
                e
                for e in dataset.examples
                if split.partition(e.source.family_id) == "heldout"
            ]
            self.assertTrue(train and heldout)
            self.assertTrue(
                {case(e) for e in train}.isdisjoint(case(e) for e in heldout)
            )
            expected = ev.Request(
                "optimization",
                train[0].output.output_id,
                train[0].output.revision,
                train[0].source.sha256,
                ARTIFACT,
                split.sha256,
                1,
            )
            [warmup] = workers(root, snapshot, "warmup", "control")
            self.assertEqual(warmup["status"], "completed")
            self.assertEqual(records(root)[2], [("control", pack(expected))])
            owners = ("optimizer-a", "optimizer-b")
            race = workers(root, snapshot, "race", *owners)
            retained = records(root)
            accounts, attempts, effects = retained
            self.assertLessEqual(
                len(effects),
                LIMITS.calls,
                "independent provider entries exceeded shared call budget",
            )
            self.assertEqual([name for name, _ in accounts], ["shared"])
            ledger = unpack(accounts[0][1])
            self.assertEqual(
                (ledger["limits"], ledger["calls"], ledger["reason"]),
                (LIMITS, 2, "calls_exhausted"),
            )
            self.assertEqual([r[1] for r in attempts], [1, 2])
            self.assertEqual(attempts[0][0], "control")
            self.assertCountEqual([result["entrants"] for result in race], [[0], [1]])
            statuses = {
                owner: result["status"]
                for owner, result in zip(owners, race, strict=True)
            }
            winner = attempts[1][0]
            self.assertIn(winner, owners)
            (loser,) = set(owners) - {winner}
            self.assertEqual(statuses[loser], "calls_exhausted")
            self.assertIn(statuses[winner], ("completed", "calls_exhausted"))
            # A rejected contender can stop the winner at its post-reservation check.
            # A charge before that guard cannot be refunded or presented as a settled call.
            self.assertIn(
                effects,
                [
                    [("control", pack(expected))],
                    [("control", pack(expected)), (winner, pack(expected))],
                ],
            )
            self.assertEqual(
                (ledger["tokens"], ledger["cost"]), (len(effects), len(effects))
            )
            pending = {str(row[1]) for row in attempts[len(effects) :]}
            self.assertEqual(set(ledger["pending"]), pending)
            self.assertEqual(set(ledger["owners"]), pending)
            for index, (owner, _, request, outcome, receipt) in enumerate(attempts):
                self.assertEqual(unpack(request), expected)
                if index < len(effects):
                    self.assertEqual((owner, request), effects[index])
                    self.assertEqual(outcome, "settled")
                    self.assertEqual(
                        unpack(receipt),
                        ev.Attempt(
                            expected, "completed", digest(train[0].gold), 1, 1, True, 0
                        ),
                    )
                else:
                    self.assertEqual((outcome, receipt), ("unknown", None))
                    self.assertEqual(statuses[winner], "calls_exhausted")
            retry = workers(root, snapshot, "retry", *owners)
            self.assertEqual([r["status"] for r in retry], ["calls_exhausted"] * 2)
            self.assertEqual(records(root), retained)
            results = [warmup, *race, *retry]
            self.assertEqual(len({r["pid"] for r in results} | {os.getpid()}), 6)
            for result in results:
                self.assertEqual(result["allowed"], sorted(case(e) for e in train))
                self.assertEqual(
                    (result["dataset"], result["split"], result["script"]),
                    (split.dataset_sha256, split.sha256, warmup["script"]),
                )
            self.assertFalse((root / "forbidden-network").exists())
