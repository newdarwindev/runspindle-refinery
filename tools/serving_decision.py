#!/usr/bin/env python3
"""Print the offline decision register. Exit 78 means deferred, never approval."""

from __future__ import annotations

import argparse
import json
import os
import stat
import sys
from pathlib import Path
from typing import Any, NoReturn

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from refinery.serving_decision import LIMIT, review, sha256  # noqa: E402

DEFAULT = ROOT / "contracts/serving-review-v1.fixture.json"
DEFAULT_SHA256 = "b521a82bc40757679984aea39550f5d2c040a49df372bf5f76ab49ad29e26ebf"
HISTORY = ROOT / "docs/serving-receipts.json"
HISTORY_SHA256 = "fda4556c20b180900632817e3fc53cf08ada493ccf19606b58785a3cad3257ed"


def read(path: Path) -> bytes:
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= LIMIT:
            raise ValueError("invalid review file")
        with os.fdopen(descriptor, "rb", closefd=False) as file:
            raw = file.read(LIMIT + 1)
        if len(raw) != info.st_size:
            raise ValueError("changed review file")
        return raw
    finally:
        os.close(descriptor)


def register(path: Path, pin: str) -> dict[str, Any]:
    decision = review(read(path), expected_sha256=pin)
    raw = read(HISTORY)
    if sha256(raw) != HISTORY_SHA256:
        raise ValueError("historical register changed")
    history = json.loads(raw)
    for gate, entry in decision["gates"].items():
        entry["prior_sources"] = [
            ref for ref, item in history.items() if gate in item["gates"]
        ]
    decision["prior_sources"] = history
    decision["prior_sources_sha256"] = HISTORY_SHA256
    return decision


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        raise ValueError("invalid review options")


def main() -> int:
    parser = _Parser(description=__doc__, allow_abbrev=False)
    parser.add_argument(
        "--snapshot", type=Path, help="already authorized sanitized metadata only"
    )
    parser.add_argument("--sha256", help="independently supplied exact snapshot digest")
    try:
        args = parser.parse_args()
        if any(
            sum(part.split("=", 1)[0] == key for part in sys.argv[1:]) > 1
            for key in ("--snapshot", "--sha256")
        ):
            raise ValueError("ambiguous options")
        if (args.snapshot is None) != (args.sha256 is None):
            raise ValueError("both inputs are required")
        result = register(
            DEFAULT if args.snapshot is None else args.snapshot,
            DEFAULT_SHA256 if args.sha256 is None else args.sha256,
        )
    except (OSError, ValueError, TypeError):
        print(
            json.dumps(
                {"decision": "blocked", "reason": "invalid_or_unavailable_snapshot"}
            )
        )
        return 2
    print(json.dumps(result, indent=2, sort_keys=True))
    return 78


if __name__ == "__main__":
    raise SystemExit(main())
