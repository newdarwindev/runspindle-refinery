"""F14 admission, one-shot dispatch, partial accounting and interruption controls."""

from __future__ import annotations

import io
import json
import socket
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest.mock import patch

from refinery import evaluation as ev
from refinery.dspy_optimizer import canonical
from refinery.f14_dispatch import (
    RUN,
    Response,
    execute,
    exposure,
    extract_usage,
    parse_response,
    plan,
    preflight,
    recover_meter,
)
from refinery.f14_quality import Record
from refinery.f14_receipts import BOUND, INPUT_MAX, MODEL, ORIGIN, RESERVE
from refinery.lineage import digest
from refinery.storage import Store, pack, unpack
from tests.f14_support import (
    TARGET,
    LocalFixture,
    approval,
    component_evidence,
    envelope,
    fixture_seal,
    sha,
)


class DispatchTests(unittest.TestCase):
    def setUp(self) -> None:
        self.store: Any = Store(":memory:")
        self.addCleanup(self.store.close)
        self.cases = self.enterContext(fixture_seal())
        self.native = component_evidence(self.cases)
        self.f = LocalFixture()
        self.network = self.enterContext(
            patch.object(socket.socket, "connect", side_effect=AssertionError)
        )
        self.external = self.enterContext(
            patch.object(subprocess, "run", side_effect=AssertionError)
        )

    def tearDown(self) -> None:
        self.network.assert_not_called()
        self.external.assert_not_called()

    def run_local(self, **options: Any) -> Record:
        return execute(
            self.store, TARGET, self.native, **{**self.f.options(), **options}
        )

    def test_public_cases_cannot_be_dispatched_or_relabelled(self) -> None:
        public = component_evidence()
        with self.assertRaisesRegex(ValueError, "public calibration"):
            execute(self.store, TARGET, public, **dict(self.f.options(), cases=None))
        for report, raw in (
            (public, self.cases),
            (self.native, None),
            (self.native, b"{}"),
        ):
            with self.assertRaises(ValueError):
                execute(self.store, TARGET, report, **dict(self.f.options(), cases=raw))
        self.assertEqual(self.f.checks, 0)
        self.assertFalse(self.f.calls or self.f.events)
        self.assertEqual(
            self.store.db.execute("SELECT count(*) FROM budgets").fetchone(), (0,)
        )

    def test_explicit_opt_in_native_pins_and_all_handlers_required(self) -> None:
        for options in (
            {"live_opt_in": False},
            {"live_opt_in": 1},
            {"authority": None},
            {"helper": None},
            {"meter": None},
        ):
            with (
                self.subTest(options=options),
                self.assertRaisesRegex(ev.Halt, "live_not_authorized"),
            ):
                self.run_local(**options)
        for target in (
            replace(TARGET, session="none"),
            replace(TARGET, lease_epoch=True),
            replace(TARGET, host="local"),
            replace(TARGET, lease_epoch=0),
        ):
            with self.assertRaisesRegex(ValueError, "unbound"):
                execute(self.store, target, self.native, **self.f.options())
        for native in (b"{}", b"null", b"garbled", b" " * 1048577):
            with self.assertRaises(ValueError):
                execute(self.store, TARGET, native, **self.f.options())
        self.assertEqual(self.f.checks, 0)
        self.assertEqual(self.f.calls, [])
        self.assertEqual(self.f.events, [])

    def test_no_self_approval_stale_observation_or_missing_qualification(self) -> None:
        bound = plan(self.store, TARGET, self.native, cases=self.cases)
        approved = approval(bound.scope)
        self.assertEqual(
            preflight(bound, self.f, self.f, utc_seconds=lambda: self.f.now),
            digest(bound.scope),
        )
        denials = [
            None,
            replace(approved, independent_reviewer=TARGET.operator),
            replace(approved, observed_utc="2026-12-28T15:29:29Z"),
            replace(approved, observed_utc="2026-12-28T15:30:01Z"),
            replace(approved, lease_end_utc="2026-12-28T15:45:00Z"),
            replace(approved, proposal_remaining_micros=BOUND.cost_microunits - 1),
            replace(approved, proposal_remaining_micros=8_000_001),
            replace(approved, reserved_usd_micros=BOUND.cost_microunits + 1),
            replace(approved, qualification_ref=""),
            replace(approved, qualification_ref=approved.approval_ref),
            replace(approved, scope_sha256=sha("other")),
            *(
                replace(approved, **dict[str, Any]({key: False}))
                for key in (
                    "project_model_approved",
                    "hard_cap_enforced",
                    "readback_ready",
                    "meter_verified",
                    "independent_qualification_verified",
                    "handoff_ready",
                    "disposable_isolated",
                )
            ),
        ]
        for i, denial in enumerate(denials):
            self.f.approve = lambda _: denial
            with (
                self.subTest(index=i),
                self.assertRaisesRegex(ev.Halt, "preflight_denied"),
            ):
                preflight(bound, self.f, self.f, utc_seconds=lambda: self.f.now)
        with self.assertRaisesRegex(ev.Halt, "approval_denied"):
            self.run_local()
        self.assertEqual(self.f.calls, [])
        self.assertEqual(
            self.store.db.execute("SELECT count(*) FROM budgets").fetchone(), (0,)
        )

    def test_different_project_epoch_or_meter_cannot_use_earlier_authority(
        self,
    ) -> None:
        bound = plan(self.store, TARGET, self.native, cases=self.cases)
        existing = approval(bound.scope)
        self.f.approve = lambda _: existing
        for target in (
            replace(TARGET, lease_epoch=15),
            replace(TARGET, project=sha("other-project")),
            replace(TARGET, trace_project=sha("other-traces")),
            replace(TARGET, meter_revision=sha("new-version")),
        ):
            with self.assertRaises(ev.Halt):
                execute(self.store, target, self.native, **self.f.options())
        with patch.object(self.f, "verify", return_value=sha("bad")):
            with self.assertRaisesRegex(ev.Halt, "preflight_denied"):
                preflight(bound, self.f, self.f, utc_seconds=lambda: self.f.now)
        self.assertEqual(self.f.calls, [])

    def test_revoke_after_reservation_before_effect_keeps_ticket(self) -> None:
        self.f.approve = (
            lambda a: replace(a, approval_ref=sha("different"))
            if self.f.checks == 3
            else a
        )
        with self.assertRaisesRegex(ev.Halt, "approval_changed"):
            self.run_local()
        self.assertEqual(len(self.f.calls), 0)
        held = exposure(self.store)
        self.assertEqual(held["state"], "blocked")
        self.assertEqual(held["unresolved_reservations"], 1)
        self.assertEqual(held["held_usd_micros"], 9216)
        self.assertIsNone(held["complete_ledger_micros"])
        self.assertFalse(held["retry_authorized"])

    def test_serial_calls_are_reserved_before_effect_and_metered_before_next(
        self,
    ) -> None:
        snapshots = []

        def inspect(response: Response) -> Response:
            count = len(self.f.calls)
            current = exposure(self.store)
            snapshots.append(
                (
                    count,
                    current["reserved_calls"],
                    current["settled_calls"],
                    current["held_usd_micros"],
                    current["verified_observations"],
                )
            )
            return response

        self.f.respond = inspect
        report = self.run_local()
        self.assertEqual(snapshots, [(i, i, i - 1, 9216, i - 1) for i in range(1, 11)])
        self.assertEqual(len(self.f.events), 10)
        self.assertEqual(len(set(e.receipt for e in self.f.events)), 10)
        self.assertTrue(report["accounting"]["authenticated"])
        self.assertEqual(report["usage"]["cost_microunits"], 9000)
        self.assertEqual(report["usage"]["tokens"], 2500)
        self.assertEqual(report["usage"]["calls"], 10)
        self.assertEqual(report["comparison"]["langfuse_delta_usd_nanos"], 0)
        self.assertEqual(report["human_acceptance"], "pending")
        self.assertEqual(report["promotion"], "not_authorized")
        self.assertEqual(exposure(self.store)["verified_langfuse_usd_nanos"], 9_000_000)
        self.assertEqual(exposure(self.store)["state"], "complete")
        for i, call in enumerate(self.f.calls):
            self.assertEqual(call.origin, ORIGIN)
            self.assertEqual(call.remaining_ms, 30000)
            self.assertEqual(call.maximum_usd_micros, 9216)
            self.assertEqual(call.maximum_input_tokens, INPUT_MAX)
            self.assertNotIn("Order |", repr(call))
            self.assertEqual(
                self.f.events[i].receipt, sha("resp_fixture_" + str(i + 1))
            )
            row = report["receipts"][i]
            self.assertEqual(row["request_sha256"], call.request_sha256)
            self.assertEqual(row["cumulative_usd_nanos"], (i + 1) * 900_000)
            self.assertEqual(row["langfuse"], self.f.readbacks[i])
        self.assertNotIn("resp_fixture_", json.dumps(report))
        self.assertNotIn("Order |", json.dumps(report))
        with self.assertRaisesRegex(ev.Halt, "already_claimed"):
            self.run_local()
        self.assertEqual(len(self.f.calls), 10)
        self.assertEqual(exposure(self.store)["state"], "complete")

    def test_cached_token_fraction_and_round_up_in_shared_budget(self) -> None:
        def cached(response: Response) -> Response:
            body = json.loads(response.body)
            body["usage"]["input_tokens_details"] = {"cached_tokens": 17}
            body["usage"]["output_tokens_details"] = {"reasoning_tokens": 29}
            return replace(response, body=canonical(body))

        self.f.respond = cached
        report = self.run_local()
        self.assertEqual(report["accounting"]["total"]["langfuse_usd_nanos"], 8_677_000)
        self.assertEqual(report["accounting"]["total"]["cached_input_tokens"], 170)
        self.assertEqual(report["accounting"]["total"]["input_tokens"], 2000)
        self.assertEqual(report["accounting"]["total"]["output_tokens"], 500)
        self.assertEqual(report["usage"]["cost_microunits"], 8680)

    def test_auth_timeout_rate_limit_unknown_do_not_retry_or_log(self) -> None:
        for code, expected in (
            (401, "provider_auth"),
            (403, "provider_auth"),
            (429, "provider_rate_limit"),
            (503, "provider_outcome_unknown"),
            (99, "invalid_provider_result"),
            (TimeoutError, "provider_timeout"),
            (PermissionError, "provider_auth"),
            (RuntimeError, "provider_outcome_unknown"),
        ):
            with self.subTest(code=code), Store(":memory:") as store:
                f = LocalFixture()

                def fail(response: Response) -> Response:
                    if isinstance(code, int):
                        return replace(
                            response, body=b"untrusted detail", http_status=code
                        )
                    raise code("untrusted detail")

                f.respond = fail
                log = io.StringIO()
                with (
                    redirect_stdout(log),
                    redirect_stderr(log),
                    self.assertRaises(ev.Halt) as error,
                ):
                    execute(store, TARGET, self.native, **f.options())
                self.assertEqual(str(error.exception), expected)
                self.assertNotIn("untrusted detail", log.getvalue())
                self.assertEqual(len(f.calls), 1)
                self.assertEqual(len(f.events), 0)
                self.assertEqual(
                    exposure(store)["held_usd_micros"], RESERVE.cost_microunits
                )
                self.assertNotIn(
                    b"untrusted detail",
                    store.db.execute(
                        "SELECT payload FROM budgets WHERE identity=?", (RUN,)
                    ).fetchone()[0],
                )

    def test_bad_provider_attribution_and_unexpected_items(self) -> None:
        good = envelope("{}")
        scope = sha("scope")
        self.assertEqual(extract_usage(good, scope).model, MODEL)
        self.assertEqual(parse_response(good), b"{}")
        update: Any
        malformed_usage: tuple[Record, ...] = (
            {"input_tokens": True},
            {"total_tokens": 251},
            {"output_tokens": 513},
            {"input_tokens_details": None},
            {"input_tokens_details": {}},
            {"input_tokens_details": {"cached_tokens": False}},
            {"output_tokens_details": None},
            {"output_tokens_details": {}},
            {"output_tokens_details": {"reasoning_tokens": 51}},
            {"output_tokens_details": {"reasoning_tokens": True}},
            {"input_tokens_details": {"cached_tokens": 201}},
        )
        for update in (
            {"id": "not-raw-response-format"},
            {"object": "other"},
            {"model": "unpriced"},
            {"service_tier": "priority"},
            {"usage": None},
            *({"usage": dict(good["usage"], **x)} for x in malformed_usage),
        ):
            with self.assertRaises(ValueError):
                extract_usage(dict(good, **update), scope)
        message = good["output"][0]
        for update in (
            {"status": "incomplete"},
            {"error": {"code": "unknown"}},
            {"incomplete_details": {}},
            {"output": []},
            {"output": [message] * 2},
            {"output": [{"type": "function_call"}]},
            {"output": [dict(message, role="system")]},
            {"output": [dict(message, content=[])]},
            {"output": [dict(message, content=[{"type": "refusal"}])]},
            {
                "output": [
                    dict(message, content=[{"type": "output_text", "text": "x" * 2049}])
                ]
            },
        ):
            with self.assertRaises(ValueError):
                parse_response(dict(good, **update))

    def test_meter_failure_reopens_for_identical_receipt_only(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "blocked.db"
            with Store(path) as store:
                self.f.mutate = lambda row: dict(row, langfuse_usd=0)
                with self.assertRaisesRegex(ev.Halt, "readback_unavailable"):
                    execute(store, TARGET, self.native, **self.f.options())
                self.assertEqual(len(self.f.calls), 1)
                self.assertEqual(len(self.f.events), 1)
                self.assertEqual(exposure(store)["verified_observations"], 0)
            with Store(path) as reopened:
                bound = plan(reopened, TARGET, self.native, cases=self.cases)
                with self.assertRaisesRegex(ev.Halt, "already_claimed"):
                    execute(reopened, TARGET, self.native, **self.f.options())
                with self.assertRaisesRegex(ev.Halt, "readback_unavailable"):
                    recover_meter(reopened, bound, self.f)
                self.f.mutate = lambda r: r
                result = recover_meter(reopened, bound, self.f)
                self.assertEqual(recover_meter(reopened, bound, self.f), result)
                self.assertEqual(len(self.f.events), 3)
                self.assertEqual(len(set(self.f.events)), 1)
                self.assertEqual(len(self.f.calls), 1)
                persisted = exposure(reopened)
                self.assertEqual(persisted["state"], "blocked")
                self.assertEqual(persisted["verified_langfuse_usd_nanos"], 900_000)
                self.assertEqual(persisted["held_usd_micros"], RESERVE.cost_microunits)
                self.assertIsNone(persisted["complete_ledger_micros"])
                with self.assertRaises(ValueError):
                    recover_meter(
                        reopened,
                        replace(
                            bound, target=replace(TARGET, project=sha("different"))
                        ),
                        self.f,
                    )

    def test_cancellation_before_claim_and_after_inflight_observation(self) -> None:
        self.f.cancel = True
        with self.assertRaisesRegex(ev.Halt, "cancelled"):
            self.run_local()
        with self.assertRaises(ValueError):
            exposure(self.store)
        self.assertEqual(self.f.calls, [])
        self.f.cancel = False

        def cancel(response: Response) -> Response:
            self.f.cancel = True
            return response

        self.f.respond = cancel
        with self.assertRaisesRegex(ev.Halt, "cancelled"):
            self.run_local()
        held = exposure(self.store)
        self.assertEqual(held["settled_calls"], 1)
        self.assertEqual(held["verified_observations"], 1)
        self.assertEqual(held["verified_langfuse_usd_nanos"], 900_000)
        self.assertEqual(held["held_usd_micros"], 0)
        self.assertEqual(len(self.f.calls), 1)
        with self.assertRaises(ValueError):
            recover_meter(
                self.store,
                plan(self.store, TARGET, self.native, cases=self.cases),
                self.f,
            )

    def test_insufficient_time_for_meter_stops_before_any_submission(self) -> None:
        def almost_out_of_time(value: Any) -> Any:
            if self.f.checks == 3:
                self.f.ms = BOUND.time_ms - 45_000
            return value

        self.f.approve = almost_out_of_time
        with self.assertRaisesRegex(ev.Halt, "time_exhausted"):
            self.run_local()
        self.assertFalse(self.f.calls or self.f.events)
        self.assertEqual(exposure(self.store)["unresolved_reservations"], 1)

    def test_time_exhaustion_or_unknown_usage_prevents_following_request(self) -> None:
        def exhaust(row: Record) -> Record:
            self.f.ms = BOUND.time_ms
            return row

        self.f.mutate = exhaust
        with self.assertRaisesRegex(ev.Halt, "time_exhausted"):
            self.run_local()
        self.assertEqual(len(self.f.calls), 1)
        self.assertEqual(exposure(self.store)["settled_calls"], 1)
        f = LocalFixture()
        f.respond = lambda response: replace(
            response, body=canonical(dict(json.loads(response.body), usage=None))
        )
        with Store(":memory:") as store:
            with self.assertRaisesRegex(ev.Halt, "invalid_provider_result"):
                execute(store, TARGET, self.native, **f.options())
            self.assertEqual(len(f.events), 0)
            self.assertEqual(len(f.calls), 1)
            self.assertEqual(exposure(store)["unresolved_reservations"], 1)

    def test_unsafe_or_incomplete_post_response_is_still_accounted(self) -> None:
        for kind in ("unknown", "unsafe", "malformed", "incomplete"):
            with self.subTest(kind=kind), Store(":memory:") as store:
                f = LocalFixture()

                def change(response: Response) -> Response:
                    if kind in {"unknown", "unsafe"}:
                        return replace(
                            response, safe=None if kind == "unknown" else False
                        )
                    body = json.loads(response.body)
                    if kind == "malformed":
                        body["output"][0]["content"][0]["text"] = (
                            "unapproved arbitrary output"
                        )
                    else:
                        body["status"] = "incomplete"
                    return replace(response, body=canonical(body))

                f.respond = change
                with self.assertRaises(ev.Halt):
                    execute(store, TARGET, self.native, **f.options())
                held = exposure(store)
                self.assertEqual(held["verified_observations"], 1)
                self.assertEqual(
                    held["settled_calls"], 0 if kind == "incomplete" else 1
                )
                self.assertEqual(held["state"], "blocked")
                self.assertEqual(len(f.calls), 1)
                self.assertEqual(len(f.events), 1)
                self.assertEqual(
                    store.db.execute(
                        "SELECT count(*) FROM objects WHERE kind='f14_facts'"
                    ).fetchone(),
                    (0,),
                )
                for (payload,) in store.db.execute(
                    "SELECT payload FROM objects WHERE kind LIKE 'f14_%'"
                ):
                    self.assertNotIn(b"unapproved arbitrary output", payload)
                    self.assertNotIn(b"resp_fixture_", payload)

    def test_repeated_response_id_or_wrong_readback_blocks_new_inference(self) -> None:
        self.f.respond = lambda response: replace(
            response,
            body=canonical(dict(json.loads(response.body), id="resp_identical")),
        )
        with self.assertRaisesRegex(ev.Halt, "duplicate_reference"):
            self.run_local()
        self.assertEqual(len(self.f.calls), 2)
        self.assertEqual(len(self.f.events), 1)
        self.assertEqual(exposure(self.store)["settled_calls"], 1)
        self.assertEqual(exposure(self.store)["unresolved_reservations"], 1)
        f = LocalFixture()
        f.mutate = lambda r: dict(r, environment="nd-api-synthetic", synthetic=True)
        with Store(":memory:") as store:
            with self.assertRaisesRegex(ev.Halt, "readback_unavailable"):
                execute(store, TARGET, self.native, **f.options())
            self.assertEqual(len(f.calls), 1)
            self.assertEqual(exposure(store)["unresolved_reservations"], 1)

    def test_second_store_cannot_race_an_inflight_call_or_resume_after_crash(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "shared.db"
            other = LocalFixture()
            collisions = []

            def crash(response: Response) -> Response:
                with Store(path) as rival:
                    with self.assertRaisesRegex(ev.Halt, "already_claimed"):
                        execute(rival, TARGET, self.native, **other.options())
                    collisions.append(exposure(rival)["state"])
                raise KeyboardInterrupt

            self.f.respond = crash
            with Store(path) as store, self.assertRaises(KeyboardInterrupt):
                execute(store, TARGET, self.native, **self.f.options())
            self.assertEqual(collisions, ["running"])
            with Store(path) as reopened:
                with self.assertRaisesRegex(ev.Halt, "already_claimed"):
                    execute(reopened, TARGET, self.native, **other.options())
                self.assertEqual(
                    exposure(reopened)["held_usd_micros"], RESERVE.cost_microunits
                )
                self.assertEqual(exposure(reopened)["reserved_calls"], 1)
            self.assertEqual(other.calls, [])
            self.assertEqual(len(self.f.calls), 1)

    def test_ledger_tamper_prevents_exposure_and_prior_budget_cannot_be_reclaimed(
        self,
    ) -> None:
        self.f.respond = lambda r: replace(r, http_status=401)
        with self.assertRaises(ev.Halt):
            self.run_local()
        raw = self.store.db.execute(
            "SELECT payload FROM budgets WHERE identity=?", (RUN,)
        ).fetchone()[0]
        self.store.db.execute(
            "UPDATE budgets SET payload=? WHERE identity=?",
            (pack(dict(unpack(raw), cost=1)), RUN),
        )
        with self.assertRaises(ValueError):
            exposure(self.store)
        self.store.db.execute("DELETE FROM experiments WHERE identity=?", (RUN,))
        with self.assertRaisesRegex(ev.Halt, "prior_budget"):
            self.run_local()
        self.assertEqual(len(self.f.calls), 1)
