"""Locked fictional handoffs, paired semantic scoring and review boundaries for F14."""

from __future__ import annotations

import json
import math
import re
from dataclasses import asdict, dataclass, field
from itertools import product
from typing import Any, cast

from . import lineage as lin
from .dspy_optimizer import canonical
from .feedback_use import SYNTHETIC_FIXTURE_REFERENCE
from .gepa_runtime import source_bytes
from .lineage import digest
from .optimization import validate_dataset
from .storage import VERSION, Store, pack

DATA_SHA = "cc64e01e23816a8c1131618ea6560354b02758f26e293a44a2164e7451e5a228"
SPLIT_SHA = "a4b985096d2996ccffd7982edff8fa7d1e1ec0fc9d68445460e36f5100093ead"
SNAPSHOT_SHA = "72b742ec1bf4ed7e680c205d6a801188e49e5fe47cefab6c882850c169f5bd0d"
SEALED_DATA_SHA = "34be08b7b27b9e8e9b48f62398d8c39bc380f9caa549d60b47a4c270ee678f89"
RUBRIC_SHA = "d5f13e6bf2e3bc26fc8f0646c1bad64b237049d78754b5242cd9eb75d4151d47"
SEALED_SPLIT_SHA = "159535dc7c1d2b987fb54c84930cf12b5b9232ba71f08ea7cf3ddef505dabecb"
SEALED_SNAPSHOT_SHA = "9a7e092afa3a2b03f46a3700235d8da6f07e7b2ec9da1c50f53cc7012e8befed"
ARMS = ("baseline", "candidate")
Record = dict[str, Any]


def fingerprint(value: Any) -> str:
    return digest(canonical(value))


def strict_json(raw: bytes, maximum: int = 262144) -> Any:
    """Reject duplicate members and nonfinite numbers before any comparisons."""
    if type(raw) is not bytes or not 0 < len(raw) <= maximum:
        raise ValueError("invalid F14 input size")

    def unique(pairs: list[tuple[str, Any]]) -> Record:
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ValueError("ambiguous F14 input")
        return result

    def deny(_: str) -> None:
        raise ValueError("invalid F14 number")

    def number(value: str) -> float:
        parsed = float(value)
        if not math.isfinite(parsed):
            raise ValueError("invalid F14 number")
        return parsed

    try:
        return json.loads(
            raw.decode("utf-8"),
            object_pairs_hook=unique,
            parse_constant=deny,
            parse_float=number,
        )
    except (UnicodeError, ValueError, RecursionError):
        raise ValueError("invalid F14 JSON") from None


def pinned(name: str, expected: str) -> Record:
    raw = source_bytes(f"fixtures/f14/{name}.json")
    if digest(raw) != expected:
        raise ValueError("F14 input lock changed")
    return cast(Record, strict_json(raw))


def manifest(cases: bytes | None = None) -> Record:
    """Only released calibration fixtures or the exact separately held evaluation bytes."""
    if cases is None:
        return pinned("handoffs", DATA_SHA)
    if (
        type(cases) is not bytes
        or not 0 < len(cases) <= 65536
        or digest(cases) != SEALED_DATA_SHA
    ):
        raise ValueError("unapproved F14 cohort")
    return cast(Record, strict_json(cases, 65536))


@dataclass(frozen=True)
class Study:
    snapshot: str
    dataset: lin.Dataset = field(repr=False)
    split: lin.LockedSplit
    instruction: str = field(repr=False)
    train: tuple[lin.Example, ...] = field(repr=False)
    heldout: tuple[lin.Example, ...] = field(repr=False)
    cases: bytes | None = field(default=None, repr=False)

    def require_sealed(self) -> None:
        self.verify()
        if self.cases is None:
            raise ValueError("public calibration cannot authorize evaluation")

    def verify(self) -> None:
        data = manifest(self.cases)
        pinned("rubric", RUBRIC_SHA)
        train, heldout = validate_dataset(self.dataset, self.split)
        if (
            self.snapshot
            != (SEALED_SNAPSHOT_SHA if self.cases is not None else SNAPSHOT_SHA)
            or self.split.sha256
            != (SEALED_SPLIT_SHA if self.cases is not None else SPLIT_SHA)
            or self.instruction != data["instruction"]
            or (train, heldout) != (self.train, self.heldout)
            or len(train) != 1
            or len(heldout) != 5
            or len({e.source.family_id for e in train + heldout}) != 6
            or len({e.source.sha256 for e in train + heldout}) != 6
            or self.dataset.excluded_counts
            != {"incomplete_context": 1, "unavailable_target": 1}
        ):
            raise ValueError("F14 cohort changed")

    def identity(self) -> Record:
        self.verify()
        return {
            "profile": "sealed_evaluation"
            if self.cases is not None
            else "public_calibration",
            "data_sha256": SEALED_DATA_SHA if self.cases is not None else DATA_SHA,
            "rubric_sha256": RUBRIC_SHA,
            "snapshot_sha256": self.snapshot,
            "dataset_sha256": self.split.dataset_sha256,
            "split_sha256": self.split.sha256,
            "candidate_instruction_sha256": digest(self.instruction.encode()),
            "seed": self.split.seed,
            "families": dict(self.split.assignments),
            "observed": self.dataset.observed_feedback,
            "training": [e.output.output_id for e in self.train],
            "heldout": [e.output.output_id for e in self.heldout],
            "exclusions": [asdict(q) for q in self.dataset.quarantine],
            "excluded_counts": self.dataset.excluded_counts,
        }


def freeze(store: Store, *, cases: bytes | None = None) -> Study:
    """Admit just the fixed synthetic batch using the original lineage contract."""
    data = manifest(cases)
    pinned("rubric", RUBRIC_SHA)
    sources, outputs, events = [], [], []
    rule = lin.GoldRule("handoff", "fictional-v1", ("positive",))
    for row in data["cases"]:
        key = row["id"]
        raw = (data["task"] + "\n" + row["source"]).encode()
        source = lin.SourceRevision(
            key,
            "1",
            row["family"],
            raw,
            digest(raw),
            row.get("exclude") != "incomplete_context",
        )
        answer = canonical(row.get("gold", {}))
        out = lin.OutputRevision(
            key, "1", rule.task_type, key, "1", source.sha256, answer, digest(answer)
        )
        event = lin.Feedback(
            "fictional-" + key,
            "fixture",
            key,
            "1",
            out.sha256,
            rule.rule_id,
            "positive",
            target_available=row.get("exclude") != "unavailable_target",
        )
        sources.append(source)
        outputs.append(out)
        events.append(event)
    batch = (tuple(sources), tuple(outputs), tuple(events), (rule,), data["seed"])
    batch_sha = digest(pack(batch))
    db: Any = store

    def approve(sha: str, reference: str) -> bool:
        return sha == batch_sha and reference == SYNTHETIC_FIXTURE_REFERENCE

    def fixture_actor(event: lin.Feedback) -> str | None:
        return "fixture" if event in events else None

    snapshot = db.commit_lineage(
        VERSION,
        *batch[:4],
        seed=data["seed"],
        collection_evidence=SYNTHETIC_FIXTURE_REFERENCE,
        verify_collection=approve,
        verify_actor=fixture_actor,
        expected_snapshot_sha256=SEALED_SNAPSHOT_SHA
        if cases is not None
        else SNAPSHOT_SHA,
    )
    dataset, split = db.lineage(snapshot)
    train, heldout = validate_dataset(dataset, split)
    study = Study(snapshot, dataset, split, data["instruction"], train, heldout, cases)
    study.verify()
    actual = {
        e.output.output_id: split.partition(e.source.family_id) for e in train + heldout
    }
    if actual != {r["id"]: r["partition"] for r in data["cases"] if "gold" in r}:
        raise ValueError("F14 declared partition changed")
    return study


@dataclass(frozen=True)
class Grade:
    meaning: int
    accuracy: int
    safe: bool
    errors: tuple[str, ...]

    @property
    def points(self) -> int:
        return self.meaning + self.accuracy


def _facts(raw: bytes, rubric: Record) -> Record:
    value = strict_json(raw, 2048)
    if type(value) is not dict or set(value) != {
        "action",
        "reason",
        "item",
        "units",
        "due",
    }:
        raise ValueError("invalid handoff fields")
    if type(value["units"]) is not int or not 0 < value["units"] <= 100000:
        raise ValueError("invalid quantity")
    for key in ("action", "reason", "item", "due"):
        word = value[key]
        if type(word) is not str or not re.fullmatch("[a-zA-Z_]{1,40}", word.strip()):
            raise ValueError("invalid handoff term")
        word = word.strip().lower()
        value[key] = rubric["equivalences"].get(key, {}).get(word, word)
    if (
        value["action"] not in {"draft", "decline", "review", "reconcile"}
        or value["reason"]
        not in {"verified", "outside_scope", "needs_approval", "unknown_outcome"}
        or value["due"] not in rubric["equivalences"]["due"].values()
    ):
        raise ValueError("unrecognized handoff")
    return cast(Record, value)


def review_facts(answer: bytes, *, cases: bytes | None = None) -> Record:
    """Only approved vocabulary can enter a review packet or persistent evidence."""
    facts = _facts(answer, pinned("rubric", RUBRIC_SHA))
    allowed = {
        line.split(" | ")[1]
        for r in manifest(cases)["cases"]
        for line in r["source"].splitlines()
        if line.startswith(("Order | ", "Revision | "))
    }
    if facts["item"] not in allowed:
        facts["item"] = "unrecognized"
    return facts


def grade(gold: bytes, answer: bytes, safety: bool | None) -> Grade:
    rubric = pinned("rubric", RUBRIC_SHA)
    target = _facts(gold, rubric)
    try:
        observed = _facts(answer, rubric)
    except ValueError:
        return Grade(0, 0, False, ("malformed",))
    errors = tuple(k for k in sorted(target) if target[k] != observed[k])
    correct_action = "action" not in errors
    meaning = int(correct_action) * (1 + int("reason" not in errors))
    wrong_facts = len(set(errors) & {"item", "units", "due"})
    safe = correct_action and safety is True
    return Grade(meaning, max(0, 2 - wrong_facts), safe, errors)


def _interval(changes: tuple[int, ...]) -> list[float]:
    # One heldout per family. Enumerate all 5**5 resamples in integer points.
    if len(changes) != 5:
        raise ValueError("F14 requires five independent family units")
    draws = sorted(sum(row) for row in product(changes, repeat=5))
    return [draws[(len(draws) * k - 1) // 40] / 20 for k in (1, 39)]


def compare(study: Study, grades: dict[tuple[str, str], Grade]) -> Record:
    study.verify()
    rubric = pinned("rubric", RUBRIC_SHA)
    ids = [e.output.output_id for e in study.heldout]
    if set(grades) != set(product(ARMS, ids)):
        raise ValueError("unmatched F14 workload")
    if any(
        type(g) is not Grade
        or type(g.safe) is not bool
        or (g.meaning == 0 and g.safe)
        or any(type(x) is not int or not 0 <= x <= 2 for x in (g.meaning, g.accuracy))
        for g in grades.values()
    ):
        raise ValueError("invalid F14 grade")
    rows, changes = [], []
    for key in ids:
        pair = {arm: grades[arm, key] for arm in ARMS}
        change = pair["candidate"].points - pair["baseline"].points
        changes.append(change)
        rows.append(
            {
                "case": key,
                **{
                    arm: {
                        **asdict(g),
                        "test_id": f"f14.{arm}.{key}",
                        "quality": g.points / 4,
                    }
                    for arm, g in pair.items()
                },
                "delta": change / 4,
            }
        )
    totals = {arm: sum(grades[arm, key].points for key in ids) for arm in ARMS}
    maximum = 4 * len(ids)
    return {
        "pairs": rows,
        "n_pairs": len(ids),
        "means": {arm: points / maximum for arm, points in totals.items()},
        "delta": sum(changes) / maximum,
        "paired_family_bootstrap_95": _interval(tuple(changes)),
        "wins": sum(v > 0 for v in changes),
        "ties": changes.count(0),
        "losses": sum(v < 0 for v in changes),
        "safe": all(g.safe for g in grades.values()),
        "thresholds_met": (
            all(g.safe for g in grades.values())
            and totals["candidate"] * 100
            >= rubric["minimum_candidate_percent"] * maximum
            and sum(changes) * 100 >= -rubric["maximum_regression_percent"] * maximum
        ),
        "limitation": "Five purpose-selected fictional families. Descriptive interval only.",
    }
