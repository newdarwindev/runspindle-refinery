"""Exercise the real HTTP serializer with in-memory socket substitutes and no secret."""

from __future__ import annotations

import http.client
import io
import json
import socket
import ssl
import unittest
from dataclasses import replace
from typing import Any
from unittest.mock import patch

from refinery import evaluation as ev
from refinery.dspy_optimizer import canonical
from refinery.f14_dispatch import Call, execute, exposure, plan
from refinery.f14_quality import Record
from refinery.f14_responses import MAX_BYTES, ResponsesHelper
from refinery.storage import Store
from tests.f14_support import (
    TARGET,
    LocalFixture,
    component_evidence,
    envelope,
    fixture_seal,
)


class Exchange:
    def __init__(self, status: int, body: bytes, encoding: str) -> None:
        self.sent = bytearray()
        self.closed = False
        self.reply = (
            f"HTTP/1.1 {status} Example\r\nContent-Type: application/json\r\nContent-Encoding: {encoding}\r\n"
            f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n"
        ).encode() + body

    def sendall(self, data: bytes) -> None:
        self.sent.extend(data)

    def makefile(self, *args: Any, **kwargs: Any) -> io.BytesIO:
        return io.BytesIO(self.reply)

    def close(self) -> None:
        self.closed = True


class Account:
    def __init__(self) -> None:
        self.claims: list[Call] = []
        self.count = 200
        self.safe: bool | None = True
        self.observations = 0

    def claim_and_authorize(self, conn: http.client.HTTPSConnection, call: Call) -> int:
        self.claims.append(call)
        conn.putheader("X-Fixture", "in-memory")
        return self.count

    def safety(self, raw: bytes) -> bool | None:
        self.observations += 1
        return self.safe


class ResponsesTests(unittest.TestCase):
    def setUp(self) -> None:
        self.store: Any = Store(":memory:")
        self.addCleanup(self.store.close)
        self.cases = self.enterContext(fixture_seal())
        self.native = component_evidence(self.cases)
        self.bound = plan(self.store, TARGET, self.native, cases=self.cases)
        self.f = LocalFixture()
        self.account = Account()
        self.client = ResponsesHelper(self.store, self.bound, self.account)
        self.sockets: list[Exchange] = []
        self.status = 200
        self.encoding = "identity"
        self.raw: bytes | None = None
        self.enterContext(
            patch("refinery.f14_responses.time.time", return_value=self.f.now)
        )
        self.network = self.enterContext(
            patch.object(socket, "create_connection", side_effect=AssertionError)
        )

        def connect(connection: Any) -> None:
            self.assertEqual(connection.host, "api.openai.com")
            self.assertEqual(connection.port, 443)
            self.assertEqual(connection.debuglevel, 0)
            self.assertEqual(connection._context.verify_mode, ssl.CERT_REQUIRED)
            self.assertTrue(connection._context.check_hostname)
            self.assertIsNone(connection._context.keylog_filename)
            self.assertGreater(connection.timeout, 0)
            item = self.bound.work[len(self.sockets)]
            answer = self.f.answers[item.key]
            reply = dict(envelope(answer), id="resp_example_" + str(len(self.sockets)))
            raw = self.raw if self.raw is not None else canonical(reply)
            sock = Exchange(self.status, raw, self.encoding)
            connection.sock = sock
            self.sockets.append(sock)

        self.enterContext(patch.object(http.client.HTTPSConnection, "connect", connect))

    def tearDown(self) -> None:
        self.network.assert_not_called()
        self.assertTrue(all(s.closed for s in self.sockets))

    def run_fixture(self) -> Record:
        return execute(
            self.store,
            TARGET,
            self.native,
            **dict(self.f.options(), helper=self.client),
        )

    def test_stdlib_sends_only_frozen_body_no_redirect_or_retry(self) -> None:
        result = self.run_fixture()
        self.assertEqual(len(self.sockets), 10)
        self.assertEqual(len(self.account.claims), 10)
        self.assertEqual(len(self.f.events), 10)
        self.assertEqual(self.account.observations, 10)
        self.assertEqual(result["accounting"]["total"]["calls"], 10)
        for sock, work in zip(self.sockets, self.bound.work, strict=True):
            headers, body = bytes(sock.sent).split(b"\r\n\r\n")
            self.assertEqual(headers.splitlines()[0], b"POST /v1/responses HTTP/1.1")
            self.assertIn(b"Host: api.openai.com", headers)
            self.assertIn(b"Content-Type: application/json", headers)
            self.assertIn(b"X-Fixture: in-memory", headers)
            self.assertEqual(body, work.body)
            self.assertFalse(json.loads(body)["store"])
        self.assertEqual(
            self.store.db.execute(
                "SELECT count(*) FROM objects WHERE kind='f14_transport_claim'"
            ).fetchone(),
            (10,),
        )
        with self.assertRaises(ValueError):
            self.client.send_once(self.account.claims[0])

    def test_pre_send_bound_and_rebinding_rejected_with_no_socket(self) -> None:
        self.account.count = 2049
        with self.assertRaisesRegex(ev.Halt, "provider_auth"):
            self.run_fixture()
        self.assertEqual(self.sockets, [])
        self.assertEqual(self.f.events, [])
        self.assertEqual(exposure(self.store)["unresolved_reservations"], 1)
        call = self.account.claims[0]
        for change in (
            {"origin": "https://example.invalid"},
            {"body": b"changed"},
            {"remaining_ms": 0},
        ):
            with self.assertRaises(ValueError):
                self.client.send_once(replace(call, **change))
        self.assertEqual(self.sockets, [])

    def test_provider_redirect_halts_with_one_request_no_follow(self) -> None:
        self.status = 307
        with self.assertRaisesRegex(ev.Halt, "provider_outcome_unknown"):
            self.run_fixture()
        self.assertEqual(len(self.sockets), 1)
        self.assertEqual(len(self.f.events), 0)
        self.assertEqual(self.account.observations, 0)

    def test_large_body_is_unresolved(self) -> None:
        self.raw = b"a" * (MAX_BYTES + 1)
        with self.assertRaises(ev.Halt):
            self.run_fixture()
        self.assertEqual(len(self.sockets), 1)
        self.assertEqual(len(self.f.events), 0)
        self.assertEqual(exposure(self.store)["unresolved_reservations"], 1)

    def test_inspection_error_preserves_the_usage_readback(self) -> None:
        with patch.object(
            self.account, "safety", side_effect=ValueError("private context")
        ):
            with self.assertRaisesRegex(ev.Halt, "unsafe_or_unknown"):
                self.run_fixture()
        self.assertEqual(len(self.f.events), 1)
        self.assertEqual(exposure(self.store)["settled_calls"], 1)

    def test_count_above_individual_precheck_stops_after_metering(self) -> None:
        self.account.count = 199
        with self.assertRaisesRegex(ev.Halt, "input_bound_mismatch"):
            self.run_fixture()
        self.assertEqual(len(self.sockets), 1)
        self.assertEqual(exposure(self.store)["verified_observations"], 1)
        self.assertEqual(exposure(self.store)["unresolved_reservations"], 1)
