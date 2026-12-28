"""Disposable Core/Refinery serving exercise with synthetic identities only.

Run with python -m tools.serving_joint --core PATH_TO_PINNED_CORE. No network,
production identity, model service or composition checkout is used in this lane.
"""

from __future__ import annotations

import argparse
import importlib
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import dataclass, replace
from hashlib import sha256
from pathlib import Path
from threading import Barrier
from typing import Any, Callable
from unittest.mock import patch

from refinery import serving
from refinery.storage import VERSION, Store, pack

ROOT = Path(__file__).resolve().parents[1]
CORE = "735ed8fde33f2a336bf6646c4bab01c88c4cd39b"
RUST = ROOT / "tools/fixtures/serving_core.rs"
ACTIONS = ("install", "replace", "restore")
OUTPUTS = ("copper", "jade", "copper")
MARKER = b"disposable-core-serving-v1"
Record = dict[str, Any]


def require(ok: bool) -> None:
    if not ok:
        raise ValueError("joint serving invariant failed")


def digest(raw: bytes) -> str:
    return sha256(raw).hexdigest()


def candidate(i: int) -> bytes:
    return json.dumps(
        {"format": "synthetic.map.v1", "responses": {"hello": OUTPUTS[i]}},
        separators=(",", ":"),
        sort_keys=True,
    ).encode()


def no_network(event: str, args: tuple[Any, ...]) -> None:
    if event in ("socket.__new__", "socket.getaddrinfo", "socket.connect"):
        raise RuntimeError("network prohibited in the fixture")


def command(directory: Path, argv: list[str], **options: Any) -> bytes:
    return bytes(
        subprocess.run(
            argv, cwd=directory, check=True, capture_output=True, timeout=900, **options
        ).stdout
    )


def check_source(core: Path) -> None:
    require(command(core, ["git", "rev-parse", "HEAD"]).decode().strip() == CORE)
    require(
        not command(core, ["git", "status", "--porcelain", "--untracked-files=all"])
    )
    require(
        command(core, ["git", "show", "HEAD:Cargo.lock"])
        == (core / "Cargo.lock").read_bytes()
    )


def compile_fixture(core: Path, output: Path) -> None:
    check_source(core)
    target = Path(
        os.environ.get("CARGO_TARGET_DIR", str(output.parent / "target"))
    ).resolve()
    require(not target.is_relative_to(core))
    raw = command(
        core,
        [
            "cargo",
            "build",
            "--offline",
            "--locked",
            "--jobs",
            "2",
            "--features",
            "candidate-approval",
            "--lib",
            "--message-format=json",
        ],
        env={**os.environ, "CARGO_TARGET_DIR": str(target)},
    )
    crates = {"runspindle_core", "ring", "serde_json", "serde", "anyhow"}
    libraries: dict[str, Path] = {}
    for line in raw.splitlines():
        entry = json.loads(line)
        name = entry.get("target", {}).get("name")
        if entry.get("reason") != "compiler-artifact" or name not in crates:
            continue
        if name == "serde" and "derive" not in entry["features"]:
            continue
        for filename in entry["filenames"]:
            path = Path(filename)
            if path.suffix == ".rlib":
                require(name not in libraries and path.resolve().is_relative_to(target))
                libraries[name] = path
    require(set(libraries) == crates)
    options = [
        opt
        for name, path in sorted(libraries.items())
        for opt in ("--extern", f"{name}={path}")
    ]
    command(
        core,
        [
            "rustc",
            "--edition=2021",
            "-Dwarnings",
            "-L",
            "dependency=" + str(target / "debug/deps"),
            *options,
            str(RUST),
            "-o",
            str(output),
        ],
    )
    check_source(core)


def call(directory: Path, action: str, data: Record) -> Any:
    result = subprocess.run(
        [str(directory.parent / "reviewer"), action],
        cwd=directory,
        input=json.dumps(data, separators=(",", ":"), sort_keys=True).encode(),
        capture_output=True,
        timeout=15,
    )
    if result.returncode == 78 and result.stderr == b"fixture authority denied\n":
        return None
    result.check_returncode()
    return json.loads(result.stdout)


def read_only(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)


def receipt(directory: Path, index: int) -> Record:
    """Use the independent Core database, never the caller's approval object."""
    with closing(read_only(directory / "approvals.sqlite")) as db:
        row = db.execute(
            "SELECT request,signature_hex,issuer,key_id,trust_epoch,receipt_sha256 "
            "FROM candidate_approvals WHERE namespace='local' AND generation=?",
            (index,),
        ).fetchone()
    require(row is not None)
    return dict(
        request=json.loads(row[0]),
        signature_hex=row[1],
        issuer=row[2],
        key_id=row[3],
        trust_epoch=row[4],
        receipt_sha256=row[5],
    )


def candidate_key(store: Any, i: int) -> str:
    row = store.db.execute(
        "SELECT identity FROM objects WHERE kind='candidate'"
    ).fetchall()
    fits = [
        key for (key,) in row if store.get("candidate", key)["content"] == candidate(i)
    ]
    require(len(fits) == 1)
    return str(fits[0])


@dataclass(frozen=True)
class CoreAuthority:
    """Verify signed scope and current authority on admission and each dispatch."""

    directory: Path
    store: Any
    index: int

    def approval(self) -> serving.Approval:
        original = self.index % 2
        record = receipt(self.directory, original)
        value = self.store.get("candidate", candidate_key(self.store, original))
        return serving.Approval(
            value["candidate_sha256"],
            value["evaluation_sha256"],
            value["policy_sha256"],
            value["environment"],
            record["issuer"],
            record["receipt_sha256"],
        )

    def __call__(self, grant: serving.Approval) -> str | None:
        if type(grant) is not serving.Approval or self.approval() != grant:
            return None
        i = self.index
        report = self.store.get("report", grant.evaluation_sha256)
        policy = self.store.get("policy", grant.policy_sha256)
        require(
            digest(pack(report)) == grant.evaluation_sha256
            and digest(pack(policy)) == grant.policy_sha256
            and report.status == "passed"
            and report.safety is True
            and report.candidate_sha256 == grant.candidate_sha256
        )
        target = receipt(self.directory, i)
        request = target["request"]
        prior = receipt(self.directory, i - 1)["request"]["candidate"] if i else None
        old = candidate_key(self.store, i - 1) if i else None
        state = serving.Registry(self.store).state("local")
        require(
            state["active"] == old
            and (state["generation"], state["pending"])
            in ((i, None), (i + 1, ACTIONS[i]))
        )
        require(
            request["generation"] == i
            and request["predecessor"] == prior
            and request["namespace"] == grant.environment == "local"
            and request["candidate"]["sha256"]
            == grant.candidate_sha256
            == digest(candidate(i))
            and request["policy_revision"] == grant.policy_sha256
            and request["request_id"] == ACTIONS[i] + ":" + grant.evaluation_sha256
            and target["issuer"] == grant.actor == "fictional-reviewer"
        )
        with closing(read_only(self.directory / "approvals.sqlite")) as db:
            head = db.execute(
                "SELECT next_generation,candidate_reference FROM approval_heads WHERE namespace='local'"
            ).fetchone()
        require(head[0] == i + 1 and json.loads(head[1]) == request["candidate"])
        if i == 2:
            # The registry preserves the original approval. Verify it as well
            # as a new generation-specific decision over its exact evidence.
            original = receipt(self.directory, 0)
            for field in (
                "candidate",
                "evaluation",
                "safety",
                "budget",
                "cost",
                "baseline",
                "dataset_manifest",
                "heldout_split",
            ):
                require(request[field] == original["request"][field])
            require(call(self.directory, "verify", original) == original)
        if call(self.directory, "verify", target) != target:
            return None
        return str(target["issuer"])


def prepare(store: Any) -> list[Record]:
    # Reuse the repository's locked lineage fixture. The clock and budget must
    # be shared even though each experiment has its own scripted provider.
    sys.path.insert(0, str(ROOT / "tests"))
    fixtures = importlib.import_module("test_durable")
    clock = fixtures.VirtualClock()
    policy = serving.SamplePolicy(
        "local", 1_000_000, 0, 2000, 2000, min_heldout_cases=2
    )
    records = []
    workloads = []
    for index, action in enumerate(ACTIONS[:2]):
        snap, exp, provider = fixtures.setup(
            store, content=candidate(index), clock=clock
        )
        report = fixtures.run(
            store,
            VERSION,
            action,
            snap,
            exp,
            provider=provider,
            synthetic_fixture=True,
            budget_id="one-shared",
        )
        data, split = store.lineage(snap)
        split.verify(data)
        usage = dict(report.usage)
        require(
            report.status == "passed"
            and report.safety is True
            and len(report.heldout_cases) == 2
            and usage["calls"] == 4 * (index + 1)
            and usage["unresolved_calls"] == 0
            and len(report.attempts) == 4
            and all(
                a.outcome == "completed" and a.safety is True for a in report.attempts
            )
        )
        require(list(provider.calls) == [a.request for a in report.attempts])
        pairs = [
            [
                (r.output_id, r.output_revision, r.source_sha256, r.split_sha256)
                for r in provider.calls
                if r.stage == role
            ]
            for role in ("baseline", "candidate")
        ]
        require(pairs[0] == pairs[1] and len(set(pairs[0])) == 2)
        workloads.append((pairs[0], report.config_sha256, report.heldout_cases))
        key = serving.Registry(store).qualify(VERSION, action, policy)
        qualified = store.get("candidate", key)
        require(
            qualified["evaluation_sha256"] == digest(pack(report))
            and qualified["candidate_sha256"] == digest(candidate(index))
        )
        records.append(
            {
                "candidate": candidate(index).decode(),
                "baseline": exp.baseline.decode(),
                "dataset": pack(data).decode(),
                "split": pack(split).decode(),
                "policy": pack(policy).decode(),
                "report": pack(report).decode(),
                "heldout": len(report.heldout_cases),
                "attempts": len(report.attempts),
                "passed": report.status == "passed",
                "safe": report.safety,
            }
        )
    require(workloads[0] == workloads[1])
    require(
        all(
            records[0][k] == records[1][k]
            for k in ("baseline", "dataset", "split", "policy")
        )
    )
    require(
        store.db.execute("SELECT identity FROM budgets").fetchall() == [("one-shared",)]
    )
    require(store.db.execute("SELECT COUNT(*) FROM attempts").fetchone() == (8,))
    return records


def issue(directory: Path, i: int, records: list[Record]) -> Record:
    data = records[i % 2]
    prior = receipt(directory, i - 1)["request"]["candidate"] if i else None
    result = call(
        directory,
        "issue",
        {**data, "activation": ACTIONS[i], "generation": i, "predecessor": prior},
    )
    require(result is not None and result == receipt(directory, i))
    request = result["request"]
    for name, field in (
        ("candidate", "candidate"),
        ("baseline", "baseline"),
        ("dataset_manifest", "dataset"),
        ("heldout_split", "split"),
    ):
        require(request[name]["sha256"] == digest(data[field].encode()))
    require(request["request_id"] == ACTIONS[i] + ":" + digest(data["report"].encode()))
    require(request["policy_revision"] == digest(data["policy"].encode()))
    require(call(directory, "verify", result) == result)
    require(call(directory, "verify", {**result, "signature_hex": "0" * 128}) is None)
    require(call(directory, "expired", result) is None)
    return {
        "action": ACTIONS[i],
        "expected_generation": i,
        "core_receipt_sha256": result["receipt_sha256"],
        "candidate_sha256": request["candidate"]["sha256"],
        "report_sha256": digest(data["report"].encode()),
        "core_evaluation_sha256": request["evaluation"]["sha256"],
        "predecessor_sha256": prior["sha256"] if prior else None,
    }


def observed(directory: Path, i: int, adapter: serving.LocalServing) -> Record:
    """Read actual persisted bytes on a separate connection plus live local prediction."""
    with closing(read_only(directory / "serving.sqlite")) as db:
        loaded = db.execute(
            "SELECT activation,generation,digest,content FROM active WHERE environment='local'"
        ).fetchone()
        history = db.execute(
            "SELECT activation,digest FROM calls ORDER BY rowid"
        ).fetchall()
    expected = digest(candidate(i))
    require(
        loaded == (ACTIONS[i], i + 1, expected, candidate(i))
        and digest(loaded[3]) == expected
    )
    require(history == [(ACTIONS[n], digest(candidate(n))) for n in range(i + 1)])
    prediction = adapter.predict("local", "hello")
    require(prediction == {"output": OUTPUTS[i], "candidate_sha256": expected})
    return {
        "action": loaded[0],
        "generation": loaded[1],
        "committed_loads": len(history),
        **prediction,
    }


def attempt(directory: Path, i: int, barrier: Barrier) -> bool:
    with closing(Store(directory / "refinery.sqlite")) as store:
        auth = CoreAuthority(directory, store, i)
        reg = serving.Registry(store, verify_approval=auth)
        key = candidate_key(store, i)
        approval = auth.approval()
        barrier.wait(10)
        try:
            reg.begin(VERSION, ACTIONS[i], key, approval, expected_generation=i)
        except ValueError as exc:
            if str(exc) not in (
                "promotion compare-and-swap conflict",
                "approval denied",
            ):
                raise
            return False
        return True


def deny(func: Callable[[], Any]) -> None:
    try:
        func()
    except ValueError:
        return
    raise ValueError("invalid promotion admitted")


def fork(directory: Path, name: str) -> Path:
    dest = directory.parent / name
    dest.mkdir(mode=0o700)
    (dest / ".fixture").write_bytes(MARKER)
    for source in directory.glob("*.sqlite"):
        with (
            closing(read_only(source)) as old,
            closing(sqlite3.connect(dest / source.name)) as new,
        ):
            old.backup(new)
    return dest


class FailedReplacement:
    """Roll back a real loader transaction by denying its replacement write."""

    def __init__(self, adapter: serving.LocalServing):
        self.adapter = adapter
        self.denied = 0

    def load(self, *args: Any) -> bool:
        def authorize(op: int, table: str | None, *rest: Any) -> int:
            if op == sqlite3.SQLITE_INSERT and table == "active":
                self.denied += 1
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK

        db = self.adapter.db
        db.set_authorizer(authorize)
        try:
            return self.adapter.load(*args) is True
        except sqlite3.DatabaseError as exc:
            if (
                getattr(exc, "sqlite_errorcode", None) != sqlite3.SQLITE_AUTH
                or self.denied != 1
                or db.in_transaction
            ):
                raise
            return False
        finally:
            db.set_authorizer(None)

    def readback(self, environment: str) -> Any:
        return self.adapter.readback(environment)


def failed_branches(directory: Path, first: Record) -> None:
    for failure in ("rejected", "revoked", "missing-report", "changed-policy"):
        out = fork(directory, failure)
        with (
            closing(Store(out / "refinery.sqlite")) as store,
            closing(serving.LocalServing(out / "serving.sqlite")) as adapter,
        ):
            auth = CoreAuthority(out, store, 1)
            reg = serving.Registry(store, verify_approval=auth)
            if failure == "rejected":
                denied = FailedReplacement(adapter)
                require(
                    reg.load(VERSION, "replace", denied) == "failed"
                    and denied.denied == 1
                )
                require(reg.state("local")["pending"] is None)
            elif failure == "revoked":

                def revoke(point: str) -> None:
                    if point == "before_candidate_load":
                        require(call(out, "revoke", receipt(out, 1)) is True)

                deny(lambda: reg.load(VERSION, "replace", adapter, checkpoint=revoke))
                require(reg.state("local")["pending"] == "replace")
                require(call(out, "verify", receipt(out, 1)) is None)
            else:
                grant = auth.approval()
                try:
                    if failure == "missing-report":
                        store.db.execute(
                            "DELETE FROM objects WHERE kind='report' AND identity=?",
                            (grant.evaluation_sha256,),
                        )
                    else:
                        store.db.execute(
                            "UPDATE objects SET payload=? WHERE kind='policy' AND identity=?",
                            (b"changed", grant.policy_sha256),
                        )
                except sqlite3.IntegrityError as exc:
                    require(str(exc) == "immutable retained record")
                else:
                    raise ValueError("mutable retained evidence")
                # Keep both immutable triggers intact. Inject a faulty evidence
                # read to check the independent authority boundary as well.
                original = store.get
                faults = []

                def changed(kind: str, identity: str) -> Any:
                    if failure == "missing-report" and kind == "report":
                        faults.append(kind)
                        raise ValueError("fixture report unavailable")
                    if failure == "changed-policy" and kind == "policy":
                        faults.append(kind)
                        return serving.Policy("local", 0, 0, 2000, 2000)
                    return original(kind, identity)

                with patch.object(store, "get", side_effect=changed):
                    deny(lambda: reg.load(VERSION, "replace", adapter))
                require(len(faults) == 1)
                require(reg.state("local")["pending"] == "replace")
                require(
                    store.db.execute(
                        "SELECT state FROM activations WHERE identity='replace'"
                    ).fetchone()
                    == ("intent",)
                )
            require(observed(out, 0, adapter) == first)
            require(reg.state("local")["active"] == candidate_key(store, 0))


def child(action: str) -> None:
    sys.addaudithook(no_network)
    directory = Path.cwd()
    require((directory / ".fixture").read_bytes() == MARKER)
    with (
        closing(Store("refinery.sqlite")) as store,
        closing(serving.LocalServing("serving.sqlite")) as adapter,
    ):
        reg = serving.Registry(
            store, verify_approval=CoreAuthority(directory, store, 1)
        )
        if action == "crash":

            def stop(point: str) -> None:
                if point == "after_candidate_load":
                    os._exit(93)

            reg.load(VERSION, "replace", adapter, checkpoint=stop)
            raise ValueError("interruption not exercised")
        require(action == "recover")
        pending = {
            "active": candidate_key(store, 0),
            "generation": 2,
            "pending": "replace",
        }
        require(reg.state("local") == pending)
        require(
            store.db.execute(
                "SELECT state FROM activations WHERE identity='replace'"
            ).fetchone()
            == ("unknown",)
        )
        before = observed(directory, 1, adapter)
        false = {"candidate_sha256": before["candidate_sha256"], "output": "copper"}
        with patch.object(serving.LocalServing, "predict", return_value=false):
            require(
                reg.reconcile_local_prediction(VERSION, "replace", adapter) == "unknown"
            )
        require(reg.state("local") == pending)
        require(reg.reconcile_local_prediction(VERSION, "replace", adapter) == "active")
        require(
            reg.state("local")
            == {"active": candidate_key(store, 1), "generation": 2, "pending": None}
        )
        require(observed(directory, 1, adapter) == before)
        print(json.dumps(before, sort_keys=True))


def restart(directory: Path) -> Record:
    code = "import sys;sys.path.insert(0,sys.argv[1]);from tools.serving_joint import child;child(sys.argv[2])"
    argv = [
        sys.executable,
        "-I",
        "-B",
        *(["-O"] if sys.flags.optimize else []),
        "-c",
        code,
        str(ROOT),
    ]
    result = subprocess.run([*argv, "crash"], cwd=directory, timeout=30)
    require(result.returncode == 93)
    return dict(json.loads(command(directory, [*argv, "recover"])))


def exercise(directory: Path) -> Record:
    directory.mkdir(mode=0o700)
    (directory / ".fixture").write_bytes(MARKER)
    with (
        closing(Store(directory / "refinery.sqlite")) as store,
        closing(serving.LocalServing(directory / "serving.sqlite")) as adapter,
    ):
        records = prepare(store)
        grants = [issue(directory, 0, records)]
        auth = CoreAuthority(directory, store, 0)
        reg = serving.Registry(store, verify_approval=auth)
        approval = auth.approval()
        key = candidate_key(store, 0)
        for bad in (
            replace(approval, actor="other"),
            replace(approval, evidence="a" * 64),
            replace(approval, environment="different"),
            replace(approval, evaluation_sha256="b" * 64),
        ):
            deny(lambda: reg.begin(VERSION, "install", key, bad, expected_generation=0))
        require(adapter.readback("local") is None)
        reg.begin(VERSION, "install", key, approval, expected_generation=0)
        require(reg.load(VERSION, "install", adapter) == "active")
        first = observed(directory, 0, adapter)
        grants.append(issue(directory, 1, records))
        other = CoreAuthority(directory, store, 1)
        reg = serving.Registry(store, verify_approval=other)
        deny(
            lambda: reg.begin(
                VERSION,
                "replace",
                candidate_key(store, 1),
                other.approval(),
                expected_generation=0,
            )
        )
        require(observed(directory, 0, adapter) == first)
        barrier = Barrier(4)
        with ThreadPoolExecutor(max_workers=4) as pool:
            winners = list(pool.map(lambda _: attempt(directory, 1, barrier), range(4)))
        require(sum(winners) == 1 and reg.state("local")["pending"] == "replace")
        failed_branches(directory, first)
        second = restart(directory)
        require(observed(directory, 1, adapter) == second)
        grants.append(issue(directory, 2, records))
        reg = serving.Registry(
            store, verify_approval=CoreAuthority(directory, store, 2)
        )
        rollback: Callable[..., str] = reg.rollback
        deny(lambda: rollback(VERSION, "restore", "local", expected_generation=1))
        require(
            rollback(VERSION, "restore", "local", expected_generation=2) == "restore"
        )
        require(reg.load(VERSION, "restore", adapter) == "active")
        final = observed(directory, 2, adapter)
        require(reg.state("local") == {"generation": 3, "active": key, "pending": None})
        require(
            grants[0]["core_evaluation_sha256"] == grants[2]["core_evaluation_sha256"]
        )
        require(store.db.execute("SELECT count(*) FROM attempts").fetchone() == (8,))
    return {
        "classification": "isolated_disposable_core_refinery",
        "core_commit": CORE,
        "authority": "Core ApprovalStore and SqliteTrustSource with a public synthetic signer",
        "framework": "scripted locked fixture",
        "heldout_cases_per_evaluation": 2,
        "scripted_attempts": 8,
        "unique_evaluations": 2,
        "budgets": 1,
        "grants": grants,
        "observations": [first, second, final],
        "promotion_contenders": 4,
        "promotion_winners": sum(winners),
        "lost_ack_exit": 93,
        "recovery_extra_loads": 0,
        "false_confirmation": "remained_unknown",
        "failed_write": "rolled_back_and_preserved_first",
        "revoked_dispatch": "fenced_pending",
        "missing_report_or_changed_policy": "injected_read_fault_stayed_intent",
        "attempted_retained_record_changes_denied": 2,
        "invalid_core_signatures_denied": len(grants),
        "expired_core_grants_denied": len(grants),
        "historical_output_preserved_after_failed_write": first,
        "paired_heldout_verified": True,
        "failure_branches": "independent SQLite backups of the pending second promotion",
        "denied_extra_committed_loads": 0,
        "external_calls": 0,
        "service_accepted": False,
        "rollback_accepted": False,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--core", type=Path, required=True)
    args = parser.parse_args()
    core = args.core.resolve(strict=True)
    sys.addaudithook(no_network)
    with tempfile.TemporaryDirectory(prefix="joint-serving-") as tmp:
        base = Path(tmp)
        compile_fixture(core, base / "reviewer")
        report = exercise(base / "case")
        check_source(core)
        report["core_lock_sha256"] = digest((core / "Cargo.lock").read_bytes())
        report["source_sha256"] = {
            p.relative_to(ROOT).as_posix(): digest(p.read_bytes())
            for p in (
                RUST,
                Path(__file__).resolve(),
                ROOT / "refinery/serving.py",
                ROOT / "tests/test_durable.py",
            )
        }
        print(json.dumps(report, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
