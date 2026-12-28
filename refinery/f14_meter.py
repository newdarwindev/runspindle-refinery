"""ND-API-01 stdin adapter. It only receives seven sanitized usage fields."""

from __future__ import annotations

import os
import stat
import subprocess
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Protocol

from .dspy_optimizer import canonical
from .f14_quality import Record, strict_json
from .f14_receipts import METER_MS, MeterEvent, check_synthetic, integer, is_sha
from .lineage import digest
from .tether_dependency import bounded_file


class Meter(Protocol):
    def verify(self) -> str:
        """Recheck project-specific metering and return the approved adapter digest."""
        ...

    def submit(self, event: MeterEvent) -> Record:
        """Send exactly this receipt, then check and return the v2 observation."""
        ...


@dataclass(frozen=True)
class LangfuseMeter:
    wrapper: Path
    revision: str

    def verify(self) -> str:
        path = self.wrapper
        info = path.lstat()
        if (
            not is_sha(self.revision)
            or path.resolve() != path
            or not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or info.st_mode & 0o022
            or not os.access(path, os.X_OK)
            or digest(bounded_file(path, 16384)) != self.revision
        ):
            raise ValueError("unapproved worker 1 meter")
        return self.revision

    def submit(self, event: MeterEvent) -> Record:
        """Only call after a real response. One submission, no inference retry."""
        self.verify()
        if type(event) is not MeterEvent:
            raise ValueError("unexpected meter input")
        event.check()
        data = canonical(asdict(event)) + b"\n"
        if not integer(len(data), 2048, 1):
            raise ValueError("invalid meter payload size")
        # The owner-provided wrapper authenticates the remote host. No provider
        # credentials, model content, raw IDs or caller environment cross this pipe.
        environment = {"PATH": "/usr/bin:/bin", "HOME": str(Path.home())}
        if "SSH_AUTH_SOCK" in os.environ:
            environment["SSH_AUTH_SOCK"] = os.environ["SSH_AUTH_SOCK"]
        try:
            result = subprocess.run(
                [str(self.wrapper)],
                input=data,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                env=environment,
                cwd=self.wrapper.parent,
                timeout=METER_MS / 1000,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            raise ValueError("worker 1 meter unavailable") from None
        if result.returncode:
            raise ValueError("worker 1 readback failed")
        value: Record = strict_json(result.stdout, 4096)
        event.validate(value)
        self.verify()
        return value


def inspect_sample(path: Path) -> None:
    """Validate only worker 1 in the supplied offline check file. No process or I/O to a service."""
    samples = [
        strict_json(line, 4096) for line in bounded_file(path, 65536).splitlines()
    ]
    found = [
        r
        for r in samples
        if type(r) is dict and r.get("session") == "ND-API-01-20261228-check"
    ]
    if len(found) != 1:
        raise ValueError("missing or repeated worker 1 sample")
    check_synthetic(found[0])
