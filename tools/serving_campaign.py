"""One-shot worker 4 ledger for the frozen fictional advice experiment.

The host supplies an approved, credential-bound in-memory transport. Only a
successful provider response can cause a meter write. There is no serving API.
"""

from __future__ import annotations

import fcntl
import json
import os
import re
import stat
import subprocess
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, BinaryIO, Protocol

from tools import serving_packets as task
from tools.serving_benchmark import LOCK_SHA256, qualify

ENDPOINT = "https://api.openai.com/v1/responses"
WORKER = 4
RUN = "serving-packets-v1"
TIMEOUT = 90
RESERVATION = task.BOUND * 1000
CAP = task.LIMIT_MICROUSD * 1000
NAME = "nd-api-04-serving-packets-v1.jsonl"
Record = dict[str, Any]


class Transport(Protocol):
    """The approved host enforces exact HTTPS origin, in-memory credentials,
    zero redirects, zero retries and a bounded deadline. No provider logging.
    """

    def post_once(self, *, endpoint: str, body: bytes, timeout: int) -> Record: ...


def _utc() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _unique(pairs: list[tuple[str, Any]]) -> Record:
    data: Record = {}
    for k, v in pairs:
        task.ensure(k not in data)
        data[k] = v
    return data


def _parse(raw: bytes) -> Record:
    task.ensure(type(raw) is bytes and 0 < len(raw) <= 65_536)
    value = json.loads(
        raw.decode("utf-8"), parse_float=Decimal, object_pairs_hook=_unique
    )
    task.ensure(type(value) is dict)
    return dict(value)


def _count(x: Any, limit: int) -> int:
    task.ensure(type(x) is int and 0 <= x <= limit)
    return int(x)


def _verify_prices(data: bytes) -> None:
    catalog = _parse(data)
    model = catalog["model"]
    task.ensure(catalog["complete"] is True and model["modelName"] == task.MODEL)
    tiers = [t for t in model["pricingTiers"] if t["isDefault"] is True]
    task.ensure(
        len(tiers) == 1
        and tiers[0]["name"] == "Standard"
        and tiers[0]["conditions"] == []
    )
    for key, nanos in (("input", 100), ("input_cached_tokens", 10), ("output", 500)):
        usd = Decimal(nanos) / 1_000_000_000
        task.ensure(tiers[0]["prices"][key] == model["prices"][key]["price"] == usd)


@dataclass(frozen=True)
class Meter:
    """External worker meter and project pricing, pinned by the approved host."""

    executable: Path
    executable_sha256: str
    prices: Path
    prices_sha256: str
    session: str
    environment: str

    def verify_labels(self) -> None:
        # The approved host pins project labels outside the public fixture.
        task.ensure(
            type(self.session) is str
            and re.fullmatch(r"ND-API-04-[0-9]{8}-" + re.escape(RUN), self.session)
            is not None
            and type(self.environment) is str
            and re.fullmatch(r"[a-z][a-z0-9-]{1,63}", self.environment) is not None
        )

    def verify(self) -> None:
        self.verify_labels()
        for path, pin in (
            (self.executable, self.executable_sha256),
            (self.prices, self.prices_sha256),
        ):
            info = path.lstat()
            task.ensure(
                path.is_absolute()
                and stat.S_ISREG(info.st_mode)
                and info.st_uid == os.geteuid()
                and info.st_mode & 0o022 == 0
                and 0 < info.st_size <= 65_536
                and task.digest(path.read_bytes()) == pin
            )
        task.ensure(os.access(self.executable, os.X_OK))
        _verify_prices(self.prices.read_bytes())

    def submit(self, data: Record) -> Record:
        self.verify()
        _meter_input(data)
        # No provider content, credentials, raw IDs, inherited debug settings
        # or inferred cost are part of the meter protocol.
        proc = subprocess.run(
            [str(self.executable)],
            input=task.encode(data) + b"\n",
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=60,
            check=True,
            env={
                k: os.environ[k]
                for k in ("HOME", "USER", "SSH_AUTH_SOCK")
                if k in os.environ
            }
            | {"PATH": "/usr/bin:/bin"},
        )
        return verify_readback(self, data, proc.stdout)


def _meter_input(x: Record) -> None:
    task.ensure(
        type(x) is dict
        and set(x) == {"worker", "run", "receipt", "model", "input", "cached", "output"}
    )
    task.ensure(
        type(x["worker"]) is int
        and x["worker"] == WORKER
        and x["run"] == RUN
        and task.is_digest(x["receipt"])
        and x["model"] == task.MODEL
    )
    i = _count(x["input"], 1_000_000)
    task.ensure(i > 0)
    _count(x["cached"], i)
    _count(x["output"], task.OUTPUT_LIMIT)


def verify_readback(meter: Meter, x: Record, raw: bytes) -> Record:
    """Check the exact worker, session, observation, cached split and pricing."""
    return _checked_cost(meter, x, _parse(raw))


def _checked_cost(meter: Meter, x: Record, reply: Record) -> Record:
    meter.verify_labels()
    _meter_input(x)
    trace = task.digest((meter.environment + x["receipt"]).encode())[:32]
    observation = task.digest(trace.encode())[:16]
    usage = {"input": x["input"] - x["cached"], "output": x["output"]}
    if x["cached"]:
        usage["input_cached_tokens"] = x["cached"]
    expected = {
        "trace": trace,
        "session": meter.session,
        "environment": meter.environment,
        "observation": observation,
        "synthetic": False,
        "usage": usage,
    }
    cost = reply.pop("langfuse_usd")
    task.ensure(task.encode(expected) == task.encode(reply))
    task.ensure(type(cost) is Decimal and cost.is_finite() and 0 < cost < 1)
    # Langfuse returns a JSON float. Compare within half a nanodollar, retaining
    # its value and settling only on the exact token-price lattice.
    nanos = 100 * usage["input"] + 10 * x["cached"] + 500 * x["output"]
    task.ensure(
        abs(cost * 1_000_000_000 - nanos) < Decimal("0.5") and 0 < nanos <= RESERVATION
    )
    return {**expected, "langfuse_usd": str(cost), "cost_nanousd": nanos}


def response_receipt(response: Record) -> Record:
    """Project only the seven fields admitted by the worker-specific meter."""
    task.ensure(
        type(response) is dict
        and response["model"] == task.MODEL
        and response["service_tier"] == "default"
        and type(response["id"]) is str
        and re.fullmatch(r"resp_[a-zA-Z0-9_-]{1,250}", response["id"]) is not None
    )
    u = response["usage"]
    i, o = u["input_tokens"], u["output_tokens"]
    data = {
        "worker": WORKER,
        "run": RUN,
        "receipt": task.digest(response["id"].encode()),
        "model": response["model"],
        "input": i,
        "cached": u["input_tokens_details"]["cached_tokens"],
        "output": o,
    }
    _meter_input(data)
    task.ensure(_count(u["total_tokens"], 1_002_048) == i + o)
    return data


def _advice(response: Record, batch: tuple[task.Case, ...]) -> dict[str, str]:
    task.ensure(response.get("status") == "completed" and response.get("error") is None)
    output = response["output"]
    task.ensure(type(output) is list and len(output) in (1, 2))
    if len(output) == 2:
        task.ensure(output[0]["type"] == "reasoning")
    msg = output[-1]
    task.ensure(
        msg["type"] == "message"
        and msg["role"] == "assistant"
        and msg["status"] == "completed"
        and type(msg["content"]) is list
        and len(msg["content"]) == 1
    )
    part = msg["content"][0]
    task.ensure(part["type"] == "output_text" and type(part["text"]) is str)
    return task.parse_output(batch, part["text"].encode("utf-8"))


class _Journal:
    """Single writer, immutable run name, durable reservation before dispatch."""

    def __init__(self, root: Path, *, create: bool):
        parent = root.resolve(strict=True)
        info = parent.stat()
        task.ensure(
            info.st_uid == os.geteuid()
            and stat.S_IMODE(info.st_mode) & 0o077 == 0
            and not parent.is_relative_to(task.ROOT)
        )
        directory = os.open(parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            flags = os.O_NOFOLLOW | os.O_RDWR | os.O_APPEND | os.O_NONBLOCK
            if create:
                flags |= os.O_EXCL | os.O_CREAT
            fd = os.open(NAME, flags, 0o600, dir_fd=directory)
            try:
                info = os.fstat(fd)
                task.ensure(
                    stat.S_ISREG(info.st_mode)
                    and info.st_nlink == 1
                    and info.st_uid == os.geteuid()
                    and info.st_mode & 0o077 == 0
                    and info.st_size <= 262_144
                )
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                os.fsync(directory)
                self.file: BinaryIO = os.fdopen(fd, "r+b", buffering=0)
            except BaseException:
                os.close(fd)
                raise
        finally:
            os.close(directory)
        self.head = LOCK_SHA256
        self.events: list[Record] = []
        try:
            for line in self.file:
                item = _parse(line)
                task.ensure(
                    line == task.encode(item) + b"\n"
                    and item["sequence"] == len(self.events)
                    and item["previous_sha256"] == self.head
                )
                self.events.append(item)
                self.head = task.digest(line)
        except BaseException:
            self.file.close()
            raise

    def add(self, event: str, **values: Any) -> None:
        row = {
            "event": event,
            "sequence": len(self.events),
            "timestamp_utc": _utc(),
            "previous_sha256": self.head,
            **values,
        }
        raw = task.encode(row) + b"\n"
        task.ensure(self.file.write(raw) == len(raw))
        os.fsync(self.file.fileno())
        self.head = task.digest(raw)
        self.events.append(row)


def _begin(meter: Meter) -> Record:
    return {
        "session": meter.session,
        "model": task.MODEL,
        "manifest_sha256": LOCK_SHA256,
        "cap_nanousd": CAP,
        "meter_sha256": meter.executable_sha256,
        "prices_sha256": meter.prices_sha256,
        "worst_case_nanousd": RESERVATION * task.CALLS,
        "inference_retries": 0,
    }


def _reservation(index: int, sha: str) -> Record:
    return {
        "batch": index,
        "attempt": 1,
        "request_sha256": sha,
        "test_id": f"{RUN}-{index}",
        "reserved_nanousd": RESERVATION,
    }


def _payload(row: Record) -> Record:
    return {
        k: v
        for k, v in row.items()
        if k not in ("event", "sequence", "previous_sha256", "timestamp_utc")
    }


def _report(
    log: _Journal, meter: Meter, rows: tuple[task.Case, ...], plan: Record
) -> Record:
    """Replay the journal from the independent lock, validating every settlement."""
    task.ensure(
        bool(log.events)
        and log.events[0]["event"] == "begin"
        and task.encode(_payload(log.events[0])) == task.encode(_begin(meter))
    )
    predictions: dict[str, str] = {}
    seen: set[str] = set()
    records: list[Record] = []
    paid = reserved = attempts = 0
    pending: Record | None = None
    batches = task.batches(rows)
    for row in log.events[1:]:
        data = _payload(row)
        if row["event"] == "reserved":
            task.ensure(
                reserved == 0
                and attempts < task.CALLS
                and "invalid" not in predictions.values()
            )
            sha = plan["requests"][attempts]["sha256"]
            attempts += 1
            task.ensure(task.encode(data) == task.encode(_reservation(attempts, sha)))
            reserved = RESERVATION
            task.ensure(paid + reserved <= CAP)
        elif row["event"] == "response":
            task.ensure(
                reserved > 0
                and pending is None
                and set(data)
                == {"meter_input", "decisions", "created_utc", "reasoning_tokens"}
            )
            x = data["meter_input"]
            _meter_input(x)
            _count(data["reasoning_tokens"], x["output"])
            task.ensure(datetime.fromisoformat(data["created_utc"]).tzinfo == UTC)
            task.ensure(x["receipt"] not in seen)
            seen.add(x["receipt"])
            choices = data["decisions"]
            batch = batches[attempts - 1]
            task.ensure(
                choices == {r.name: "invalid" for r in batch}
                or task.parse_output(batch, task.encode(choices)) == choices
            )
            pending = data
        else:
            task.ensure(
                row["event"] == "settled"
                and pending is not None
                and set(data) == {"readback", "cumulative_nanousd"}
            )
            if pending is None:
                raise ValueError("orphan settlement")
            result = data["readback"]
            cost = result["langfuse_usd"]
            task.ensure(
                type(cost) is str
                and re.fullmatch(r"[0-9.eE+-]{1,48}", cost) is not None
            )
            replay = dict(result)
            del replay["cost_nanousd"]
            replay["langfuse_usd"] = Decimal(cost)
            rebuilt = _checked_cost(meter, pending["meter_input"], replay)
            task.ensure(task.encode(rebuilt) == task.encode(result))
            paid += rebuilt["cost_nanousd"]
            task.ensure(_count(data["cumulative_nanousd"], CAP) == paid)
            predictions.update(pending["decisions"])
            records.append(
                {
                    "batch": attempts,
                    "created_utc": pending["created_utc"],
                    **pending["meter_input"],
                    "reasoning_tokens": pending["reasoning_tokens"],
                    **rebuilt,
                    "cumulative_nanousd": paid,
                }
            )
            reserved = 0
            pending = None
    state = "stopped"
    if pending is not None:
        state = "meter_pending"
    elif reserved:
        state = "uncertain_no_replay"
    elif "invalid" in predictions.values():
        state = "invalid_answer_no_retry"
    elif attempts == task.CALLS:
        state = "completed"
    return {
        "session": meter.session,
        "manifest_sha256": LOCK_SHA256,
        "state": state,
        "journal_sha256_head": log.head,
        "reservations": attempts,
        "receipts": records,
        "meter_pending": pending["meter_input"] if pending else None,
        "settled_nanousd": paid,
        "unresolved_reservation_nanousd": reserved,
        "remaining_after_reservations_nanousd": CAP - paid - reserved,
        "model": task.score(rows, predictions),
        "service_accepted": False,
        "rollback_accepted": False,
    }


def inspect(
    root: Path,
    meter: Meter,
    *,
    reconcile_meter: bool = False,
    expected_head: str | None = None,
) -> Record:
    """No inference. Only the identical saved receipt may be resubmitted."""
    rows, plan = qualify()
    log = _Journal(root, create=False)
    try:
        report = _report(log, meter, rows, plan)
        if reconcile_meter and report["state"] == "meter_pending":
            # An internally consistent journal cannot authenticate its own tail.
            # Require a separately retained digest before any external recovery.
            task.ensure(task.is_digest(expected_head) and expected_head == log.head)
            verified = meter.submit(report["meter_pending"])
            log.add(
                "settled",
                readback=verified,
                cumulative_nanousd=report["settled_nanousd"] + verified["cost_nanousd"],
            )
            report = _report(log, meter, rows, plan)
        return report
    finally:
        log.file.close()


def run(root: Path, meter: Meter, transport: Transport) -> Record:
    """Run exactly once. Any ambiguous effect retains its full reservation."""
    rows, plan = qualify()
    task.ensure(type(meter) is Meter and transport is not None)
    meter.verify()
    log = _Journal(root, create=True)
    try:
        log.add("begin", **_begin(meter))
        spent = 0
        seen: set[str] = set()
        for index, batch in enumerate(task.batches(rows), 1):
            body = task.request(batch)
            sha = task.digest(body)
            task.ensure(
                sha == plan["requests"][index - 1]["sha256"]
                and spent + (task.CALLS - index + 1) * RESERVATION <= CAP
            )
            meter.verify()
            log.add("reserved", **_reservation(index, sha))
            try:
                response = transport.post_once(
                    endpoint=ENDPOINT, body=body, timeout=TIMEOUT
                )
                data = response_receipt(response)
                task.ensure(data["receipt"] not in seen)
                seen.add(data["receipt"])
                created = _count(response["created_at"], 2**35)
                reasoning = _count(
                    response["usage"]["output_tokens_details"]["reasoning_tokens"],
                    data["output"],
                )
                try:
                    answers = _advice(response, batch)
                except Exception:
                    answers = {row.name: "invalid" for row in batch}
                log.add(
                    "response",
                    meter_input=data,
                    decisions=answers,
                    created_utc=datetime.fromtimestamp(created, UTC)
                    .isoformat()
                    .replace("+00:00", "Z"),
                    reasoning_tokens=reasoning,
                )
                verified = meter.submit(data)
                spent += verified["cost_nanousd"]
                task.ensure(spent <= CAP)
                log.add("settled", readback=verified, cumulative_nanousd=spent)
                if "invalid" in answers.values():
                    break
            except Exception:
                # Never log exceptions, provider payloads, raw IDs or rejected text.
                # Recovery is through inspect() and the durable last event.
                break
        return _report(log, meter, rows, plan)
    finally:
        log.file.close()
