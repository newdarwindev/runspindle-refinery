"""Component-only F14 fixtures. No framework imports, network, key or real readback."""

from __future__ import annotations

import importlib
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict
from functools import lru_cache
from types import SimpleNamespace
from typing import Any, Callable
from unittest.mock import patch

from refinery import f14_quality, gepa_codec, gepa_optimizer, gepa_runtime
from refinery.dspy_optimizer import canonical, case
from refinery.f14_calibration import _pairs, _read_scores, native_session
from refinery.f14_dispatch import Approval, Call, Response, Target
from refinery.f14_quality import Record, freeze
from refinery.f14_receipts import BOUND, MODEL, MeterEvent, utc
from refinery.gepa_evidence import GEPACompiled
from refinery.lineage import digest
from refinery.storage import Store
from tools.f14_native import source_hashes

NOW = "2026-12-28T15:30:00Z"


def sha(value: str) -> str:
    return digest(value.encode())


TARGET = Target(
    sha("organization"),
    sha("project"),
    sha("trace_project"),
    sha("meter_revision"),
    sha("host"),
    sha("session"),
    sha("operator"),
    sha("helper_revision"),
    sha("client_revision"),
    sha("adapter_revision"),
    sha("composition_revision"),
    sha("component_revision"),
    lease_epoch=14,
)


@contextmanager
def fixture_seal() -> Iterator[bytes]:
    """Use a test-only set of three pins. No unreleased data or positive approvals."""
    cases = gepa_runtime.source_bytes("fixtures/f14/handoffs.json") + b"\n"
    with patch.multiple(
        f14_quality,
        SEALED_DATA_SHA=digest(cases),
        SEALED_SPLIT_SHA=f14_quality.SPLIT_SHA,
        SEALED_SNAPSHOT_SHA=f14_quality.SNAPSHOT_SHA,
    ):
        yield cases


@lru_cache(maxsize=2)
def component_evidence(cases: bytes | None = None) -> bytes:
    """Exercise real SQLite, original dispatch and codec with hand-driven component inputs.

    This memory-only shape tests the structural verifier. It has no trusted
    independent review, authority, framework or billing provenance.
    """
    with Store(":memory:") as store:
        study = freeze(store, cases=cases)
        owner = native_session(store, study)
        example = study.train[0]
        owner.claim_compile()
        transport = gepa_optimizer.Transport(
            example,
            study.split,
            config=owner.config,
            provider=owner.provider,
            budget=owner.budget(),
            per_call=owner.per_call,
            check_use=lambda: owner.guard("optimization"),
        )

        def predict(**_: Any) -> Any:
            return transport.forward([])

        def reflect(**kwargs: Any) -> Any:
            return SimpleNamespace(
                instruction=predict(**kwargs).choices[0].message.content.splitlines()[1]
            )

        for _ in range(2):
            initial = transport.invoke_sealed(
                predict, "optimization", gepa_codec.INITIAL, case(example)
            )
        transport.propose(
            reflect,
            candidate={"predict": gepa_codec.INITIAL},
            components_to_update=["predict"],
            reflective_dataset={
                "predict": [
                    {
                        "Inputs": {"case": case(example)},
                        "Generated Outputs": {
                            "answer": initial.choices[0].message.content.splitlines()[1]
                        },
                        "Feedback": "incorrect",
                    }
                ]
            },
        )
        instruction, payload, attempt = transport.proposals[0]
        for _ in range(2):
            transport.invoke_sealed(predict, "optimization", instruction, case(example))
        prefix = tuple(transport.attempts)
        candidate = gepa_codec.encode(
            instruction,
            payload,
            attempt,
            study.dataset,
            study.split,
            owner.config,
            prefix,
        )
        compiled = GEPACompiled(
            "compiled",
            None,
            owner.config,
            candidate,
            digest(candidate),
            prefix,
            tuple(sorted(owner.budget().snapshot().items())),
        )
        owner.commit_compiled(compiled)
        # Reuse the repository's manual held-out driver, which exercises original Dispatch.
        fixture: Any = importlib.import_module("test_gepa_heldout").HeldoutTests()
        fixture.s = owner
        fixture.heldout = study.heldout
        evaluated = fixture.evaluate_fixture()
        measurement = owner.measured_heldout(include_cohort=True)
        quality, trace = _read_scores(
            study,
            evaluated["attempts"],
            _pairs(study),
            (gepa_codec.baseline_artifact(), digest(candidate)),
        )
        result = {
            "schema": "refinery.f14.native.v1",
            "evidence_class": "offline_scripted_provider",
            "runtime_sha256": gepa_runtime.source_identity(),
            "cohort": study.identity(),
            "measurement": measurement,
            "quality": quality,
            "trace": trace,
            "synthetic_ledger": evaluated["usage"],
            "compile_attempts": [asdict(a) for a in prefix],
            "evaluation_attempts": [asdict(a) for a in evaluated["attempts"]],
            "compiled": candidate.decode(),
            "promotion": "not_authorized",
            "independent_review": None,
            "live_provider_calls": 0,
        }
        return canonical(
            {
                "schema": "refinery.f14.repetitions.v1",
                "sources": source_hashes(),
                "adoption_sha256": gepa_runtime.ADOPTION_SHA256,
                "network_attempts": 0,
                "runs": [result, result],
            }
        )


def approval(scope: bytes) -> Approval:
    return Approval(
        digest(scope),
        sha("approval"),
        sha("qualification"),
        sha("separate reviewer"),
        sha("reserve"),
        sha("trace policy"),
        NOW,
        "2026-12-28T16:40:00Z",
        1000000,
        BOUND.cost_microunits,
        hard_cap_enforced=True,
        readback_ready=True,
        independent_qualification_verified=True,
        project_model_approved=True,
        disposable_isolated=True,
        handoff_ready=True,
        meter_verified=True,
    )


def envelope(answer: str) -> Record:
    return {
        "object": "response",
        "id": "resp_fixture",
        "model": MODEL,
        "status": "completed",
        "service_tier": "default",
        "usage": {
            "input_tokens": 200,
            "output_tokens": 50,
            "total_tokens": 250,
            "input_tokens_details": {"cached_tokens": 0},
            "output_tokens_details": {"reasoning_tokens": 0},
        },
        "output": [
            {
                "type": "message",
                "role": "assistant",
                "status": "completed",
                "content": [{"type": "output_text", "text": answer}],
            }
        ],
    }


class LocalFixture:
    """All approvals, model outputs, token counts and prices here are invented."""

    def __init__(self) -> None:
        self.now = utc(NOW)
        self.ms = 0
        self.cancel = False
        self.calls: list[Call] = []
        self.readbacks: list[Record] = []
        self.checks = 0
        self.events: list[MeterEvent] = []
        self.approve: Callable[[Approval], Approval | None] = lambda x: x
        self.respond: Callable[[Response], Response] = lambda x: x
        self.mutate: Callable[[Record], Any] = lambda x: x
        with Store(":memory:") as store:
            study = freeze(store)
            self.answers = {e.output.output_id: e.gold.decode() for e in study.heldout}

    def current(self, scope: bytes) -> Approval | None:
        self.checks += 1
        return self.approve(approval(scope))

    def send_once(self, call: Call) -> Response:
        self.calls.append(call)
        self.ms += 40
        answer = self.answers[call.test_id.split(".")[-1]]
        body = dict(envelope(answer), id="resp_fixture_" + str(len(self.calls)))
        return self.respond(Response(canonical(body), True))

    def verify(self) -> str:
        return TARGET.meter_revision

    def submit(self, event: MeterEvent) -> Record:
        self.events.append(event)
        record: Record = self.mutate(readback(event))
        self.readbacks.append(record)
        return record

    def options(self) -> Record:
        return {
            "cases": gepa_runtime.source_bytes("fixtures/f14/handoffs.json") + b"\n",
            "authority": self,
            "helper": self,
            "meter": self,
            "live_opt_in": True,
            "cancelled": lambda: self.cancel,
            "clock_ms": lambda: self.ms,
            "utc_seconds": lambda: self.now,
        }


def readback(event: MeterEvent) -> Record:
    """Emulate only in memory. No use of the real meter or any external service."""
    trace = sha("nd-api-evaluation" + event.receipt)[:32]
    usage = {"input": event.input - event.cached, "output": event.output}
    if event.cached:
        usage["input_cached_tokens"] = event.cached
    return {
        "session": "ND-API-01-20261228-" + event.run,
        "trace": trace,
        "observation": sha(trace)[:16],
        "environment": "nd-api-evaluation",
        "usage": usage,
        "langfuse_usd": (
            (event.input - event.cached) * 2 + event.output * 10 + event.cached * 0.1
        )
        / 1_000_000,
        "synthetic": False,
    }
