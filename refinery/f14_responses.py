"""Single-request Responses client for an already approved, disposable account helper.

Credentials are never accepted as project data. An external in-memory account
capability attaches authorization only to the pending, exact-origin HTTPS request.
"""

from __future__ import annotations

import http.client
import ssl
import time
from dataclasses import dataclass, field
from typing import Any, Protocol
from urllib.parse import urlsplit

from . import evaluation as ev
from .f14_dispatch import RUN, Call, Plan, Response, _authorization, exposure
from .f14_receipts import INPUT_MAX, ORIGIN, PROVIDER_MS, RESERVE, integer
from .lineage import digest
from .storage import Store, pack, unpack

MAX_BYTES = 262144


class AuthorizedAccount(Protocol):
    """Owned by the approved secret-handling environment, never reconstructed from a file."""

    def claim_and_authorize(
        self, connection: http.client.HTTPSConnection, call: Call
    ) -> int:
        """Verify scope, deadline, lease, cancellation, input count and global one-shot claim.

        Attach authorization only in memory, without performing I/O on the connection.
        Return the independently bounded input count. Reject any duplicate claim.
        """
        ...

    def safety(self, data: bytes) -> bool | None:
        """Independent in-memory observation. Unknown safety always blocks acceptance."""
        ...


@dataclass(frozen=True)
class ResponsesHelper:
    store: Store = field(repr=False)
    bound: Plan = field(repr=False)
    account: AuthorizedAccount = field(repr=False)

    def _ticket(self, call: Call, *, claim: bool = False) -> int:
        self.bound.verify()
        state = exposure(self.store)
        if (
            state["state"] != "running"
            or state["unresolved_reservations"] != 1
            or state["verified_observations"] != state["settled_calls"]
            or state["scope_sha256"] != digest(self.bound.scope)
            or call.approval.scope_sha256 != state["scope_sha256"]
            or call.origin != ORIGIN
            or call.maximum_input_tokens != INPUT_MAX
            or call.maximum_usd_micros != RESERVE.cost_microunits
            or not integer(call.remaining_ms, PROVIDER_MS, 1)
        ):
            raise ValueError("F14 request not reserved")
        ticket: int = state["reserved_calls"]
        now = int(time.time())
        refs = _authorization(
            call.approval,
            self.bound,
            now,
            now,
            state["settled_ledger_micros"] if state["settled_calls"] else 0,
        )
        item = self.bound.work[ticket - 1]
        if (
            call.test_id != item.test_id
            or call.request_sha256 != item.request_sha256
            or type(call.body) is not bytes
            or call.body != item.body
        ):
            raise ValueError("F14 body outside approved scope")
        expected = ev.Request(
            item.arm,
            item.key,
            "1",
            item.source_sha256,
            item.artifact_sha256,
            self.bound.study.split.sha256,
            1,
        )
        db: Any = self.store
        with db.transaction() as tx:
            row = tx.execute(
                "SELECT request,outcome FROM attempts WHERE experiment=? AND ticket=?",
                (RUN, ticket),
            ).fetchone()
            raw = tx.execute(
                "SELECT payload FROM budgets WHERE identity=?", (RUN,)
            ).fetchone()
            binding = tx.execute(
                "SELECT binding,state FROM experiments WHERE identity=?", (RUN,)
            ).fetchone()
            if binding != (pack((self.bound.scope, refs)), "running"):
                raise ValueError("F14 client approval changed")
            if row != (pack(expected), "unknown") or raw is None:
                raise ValueError("F14 pending ownership changed")
            budget = unpack(raw[0])
            if (
                budget["reason"] is not None
                or budget["time_unknown"]
                or budget["pending"] != {str(ticket): RESERVE}
            ):
                raise ValueError("F14 reservation no longer current")
            if tx.execute(
                "SELECT 1 FROM objects WHERE kind IN ('f14_transport_claim','f14_meter_event') AND identity=?",
                (item.test_id,),
            ).fetchone():
                raise ValueError("F14 request already submitted")
            if claim:
                db.put(
                    tx,
                    "f14_transport_claim",
                    item.test_id,
                    (ticket, call.request_sha256, call.approval.scope_sha256),
                )
        return ticket

    def send_once(self, call: Call) -> Response:
        """Only POST to the fixed TLS endpoint. No proxy, redirect, SDK or retry path."""
        deadline = time.monotonic() + call.remaining_ms / 1000
        ticket = self._ticket(call)
        origin = urlsplit(ORIGIN)
        if origin.hostname != "api.openai.com" or origin.path != "/v1/responses":
            raise ValueError("F14 endpoint changed")
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.load_default_certs()
        connection = http.client.HTTPSConnection(
            origin.hostname, 443, timeout=call.remaining_ms / 1000, context=context
        )
        connection.set_debuglevel(0)
        try:
            connection.putrequest("POST", origin.path, skip_accept_encoding=True)
            connection.putheader("Content-Type", "application/json")
            connection.putheader("Content-Length", str(len(call.body)))
            connection.putheader("Connection", "close")
            count = self.account.claim_and_authorize(connection, call)
            if (
                not integer(count, INPUT_MAX, 1)
                or connection.host != origin.hostname
                or connection.port != 443
                or connection.sock is not None
                or self._ticket(call, claim=True) != ticket
            ):
                raise PermissionError("F14 authorization denied")
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError
            connection.timeout = remaining
            connection.endheaders(call.body)
            with connection.getresponse() as reply:
                if reply.status != 200:
                    return Response(b"", None, reply.status)
                if reply.getheader("Content-Encoding", "identity") != "identity":
                    raise ValueError("unexpected F14 response encoding")
                data = reply.read(MAX_BYTES + 1)
                if not data or len(data) > MAX_BYTES:
                    raise ValueError("invalid F14 response size")
        finally:
            connection.close()
        try:
            safe = self.account.safety(data)
        except Exception:
            safe = None
        return Response(data, safe, input_ceiling=count)
