"""Shared stubs and factories for sandbox_proxy unit tests.

- `StaticLookup` — `SandboxIPLookup` stub keyed by source IP.
- `make_resolved_sandbox` / `make_flow` / `make_matched_actions` — value
  + mitmproxy-flow factories.
- `StubResolver` — identity resolver stub (sandbox + session) for the gate.
- `RecordingCredentialResolver` — `CredentialResolver` stub recording the
  claim/resolve calls a dispatcher made on it.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import errno
import socket
import ssl
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock
from uuid import UUID, uuid4

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from mitmproxy import http
from mitmproxy.tools.dump import DumpMaster

from onyx.cache.interface import CacheBackend
from onyx.db.enums import ActionPolicy, IntegrationKind
from onyx.external_apps.matching.engine import (
    AllMatchedActions,
    GatedTarget,
    MatchedAction,
)
from onyx.integrations.models import ApiShape, UsableIntegrationIds
from onyx.sandbox_proxy import destination_policy
from onyx.sandbox_proxy.credential_injection import CredentialResolver
from onyx.sandbox_proxy.models import InjectionContext
from onyx.sandbox_proxy.request_evaluator import RequestEvaluator
from onyx.sandbox_proxy.resolvers.mcp_matching import (
    CraftMCPTarget,
    IntegrationMatchTarget,
)
from onyx.sandbox_proxy.sandbox_identity.models import ResolvedSandbox, SandboxIdentity
from onyx.sandbox_proxy.sandbox_identity.resolution import (
    SandboxIdentityResolver,
    SandboxIPLookup,
)

_SANDBOX_ID = UUID("11111111-1111-1111-1111-111111111111")


class StaticLookup(SandboxIPLookup):
    """`SandboxIPLookup` Protocol stub with a fixed in-memory map.

    Two shapes: `StaticLookup({ip: identity, ...})` keys by source IP;
    `StaticLookup.single(identity_or_none)` returns the same identity for any IP.
    """

    def __init__(
        self,
        cache: dict[str, SandboxIdentity] | None = None,
        *,
        single: SandboxIdentity | None = None,
        single_mode: bool = False,
    ) -> None:
        self._cache: dict[str, SandboxIdentity] = cache or {}
        self._single = single
        self._single_mode = single_mode

    @classmethod
    def single(cls, identity: SandboxIdentity | None) -> "StaticLookup":
        """Return `identity` for any source IP (or `None` for none)."""
        return cls(single=identity, single_mode=True)

    def start(self) -> None:
        return None

    def lookup(self, src_ip: str) -> SandboxIdentity | None:
        if self._single_mode:
            return self._single
        return self._cache.get(src_ip)

    def wait_for_initial_sync(
        self,
        timeout_seconds: float,  # noqa: ARG002
    ) -> bool:
        return True

    def is_synced(self) -> bool:
        return True

    def stop(self) -> None:
        return None


def mcp_targets(*endpoints: CraftMCPTarget) -> tuple[IntegrationMatchTarget, ...]:
    return tuple(
        IntegrationMatchTarget(
            integration_id=endpoint.server_id,
            kind=IntegrationKind.MCP,
            endpoint=endpoint,
        )
        for endpoint in endpoints
    )


def make_resolved_sandbox(
    *,
    user_id: UUID | None = None,
    tenant_id: str = "public",
    sandbox_id: UUID = _SANDBOX_ID,
    sandbox_name: str = "sandbox-aaaa1111",
    sandbox_ip: str = "10.0.0.1",
) -> ResolvedSandbox:
    return ResolvedSandbox(
        sandbox_id=sandbox_id,
        user_id=user_id if user_id is not None else uuid4(),
        tenant_id=tenant_id,
        sandbox_name=sandbox_name,
        sandbox_ip=sandbox_ip,
    )


def make_flow(
    *,
    host: str = "slack.com",
    peername: tuple[str, int] | None = ("10.0.0.1", 12345),
    raw_content: bytes | None = b"{}",
    port: int = 443,
    scheme: str = "https",
    method: str = "POST",
    path_components: tuple[str, ...] = (),
    conn_id: str = "conn-default",
    proxy_auth: str | None = None,
    headers: dict[str, str] | None = None,
) -> http.HTTPFlow:
    flow = MagicMock(spec=http.HTTPFlow)
    flow.id = str(uuid4())
    flow.client_conn = MagicMock()
    flow.client_conn.peername = peername
    flow.client_conn.id = conn_id
    flow.request = MagicMock()
    flow.request.host = host
    flow.request.port = port
    flow.request.scheme = scheme
    flow.request.method = method
    flow.request.path_components = path_components
    flow.request.raw_content = raw_content
    flow.request.stream = False
    # Real dict (not MagicMock) so `.get(...)` and the metadata flag lookups
    # behave; seed arbitrary headers and/or the session tag.
    request_headers = dict(headers) if headers is not None else {}
    if proxy_auth is not None:
        request_headers["Proxy-Authorization"] = proxy_auth
    flow.request.headers = request_headers
    flow.response = None
    flow.metadata = {}
    return flow


class StubResolver(SandboxIdentityResolver):
    """`SandboxIdentityResolver` stub with canned returns (resolves sandbox + chat)."""

    def __init__(
        self,
        *,
        sandbox: ResolvedSandbox | None = None,
        sandbox_exc: Exception | None = None,
        chat_session: UUID | None = None,
        chat_session_exc: Exception | None = None,
    ) -> None:
        self._sandbox = sandbox
        self._sandbox_exc = sandbox_exc
        self._chat_session = chat_session
        self._chat_session_exc = chat_session_exc
        self.resolve_sandbox_calls = 0
        self.resolve_chat_session_calls: list[tuple[UUID, UUID, str]] = []

    def resolve_sandbox(
        self,
        src_ip: str,  # noqa: ARG002
    ) -> ResolvedSandbox | None:
        self.resolve_sandbox_calls += 1
        if self._sandbox_exc is not None:
            raise self._sandbox_exc
        return self._sandbox

    def resolve_chat_session(
        self,
        session_id: UUID,
        user_id: UUID,
        tenant_id: str,
    ) -> UUID | None:
        self.resolve_chat_session_calls.append((session_id, user_id, tenant_id))
        if self._chat_session_exc is not None:
            raise self._chat_session_exc
        return self._chat_session


class RecordingCredentialResolver(CredentialResolver):
    """`CredentialResolver` stub: configurable claim + canned headers/exception.

    Records every `(request, ctx)` claim probe and every `ctx` it was asked to
    resolve so tests can assert the dispatcher routed correctly.
    """

    def __init__(
        self,
        *,
        claims_result: bool = True,
        headers: dict[str, str] | None = None,
        exc: Exception | None = None,
    ) -> None:
        self._claims_result = claims_result
        self._headers = headers if headers is not None else {}
        self._exc = exc
        self.claims_calls: list[tuple[http.Request, InjectionContext]] = []
        self.resolve_calls: list[InjectionContext] = []

    def claims(self, request: http.Request, ctx: InjectionContext) -> bool:
        self.claims_calls.append((request, ctx))
        return self._claims_result

    def resolve(
        self,
        request: http.Request,  # noqa: ARG002
        ctx: InjectionContext,
    ) -> dict[str, str]:
        self.resolve_calls.append(ctx)
        if self._exc is not None:
            raise self._exc
        return dict(self._headers)


def make_matched_actions(
    *,
    action_type: str = "slack.messages.write",
    display_name: str = "Post a message",
    description: str = "Post a message to a channel or conversation.",
    payload: dict[str, Any] | None = None,
    policy: ActionPolicy = ActionPolicy.ASK,
    external_app_id: int = 42,
    app_name: str = "Slack",
) -> AllMatchedActions:
    """Factory for single-action `AllMatchedActions` test rows."""
    return AllMatchedActions(
        actions=(
            MatchedAction(
                action_type=action_type,
                display_name=display_name,
                description=description,
                policy=policy,
            ),
        ),
        target=GatedTarget(
            integration_id=external_app_id,
            kind=IntegrationKind.API,
            app_name=app_name,
            api_shape=ApiShape.PRESET,
        ),
        payload=payload if payload is not None else {},
    )


async def wait_for_proxy_listener(master: DumpMaster, task: asyncio.Task[None]) -> int:
    """Return the assigned port after mitmproxy starts its listener."""
    for _ in range(100):
        if task.done():
            await task
            pytest.fail("Proxy exited before listening")
        listeners: list[tuple[str, int]] = list(
            master.addons.get("proxyserver").listen_addrs()
        )
        if listeners:
            return listeners[0][1]
        await asyncio.sleep(0.05)
    pytest.fail("Proxy did not bind")


class NoMatchedRequest(RequestEvaluator):
    def evaluate(
        self,
        request: http.Request,  # noqa: ARG002
        tenant_id: str,  # noqa: ARG002
        user_id: UUID,  # noqa: ARG002
        session_tag: UUID | None = None,  # noqa: ARG002
    ) -> AllMatchedActions | None:
        return None


def unused_cache(_tenant_id: str) -> CacheBackend:
    raise AssertionError("Off-catalog requests do not use the approval cache")


@pytest.fixture
def mcp_ssrf_settings(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    """Allow test loopback servers through the real SSRF address checks."""
    from onyx.server.security.models import SSRFProtectionLevel

    settings = MagicMock(ssrf_protection_level=SSRFProtectionLevel.DISABLED)

    def read_settings(*, allow_fallback: bool = True) -> MagicMock:
        assert not allow_fallback
        return settings

    monkeypatch.setattr(
        "onyx.sandbox_proxy.destination_policy.get_security_settings", read_settings
    )
    return settings


def make_tls_context(tmp_path: Path, hostname: str) -> tuple[ssl.SSLContext, Path]:
    key: rsa.RSAPrivateKey = rsa.generate_private_key(
        public_exponent=65537, key_size=2048
    )
    subject: x509.Name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, hostname)])
    now: dt.datetime = dt.datetime.now(dt.timezone.utc)
    certificate: x509.Certificate = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(minutes=1))
        .not_valid_after(now + dt.timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(
            x509.SubjectAlternativeName([x509.DNSName(hostname)]), critical=False
        )
        .sign(key, hashes.SHA256())
    )
    cert_path: Path = tmp_path / "upstream.crt"
    key_path: Path = tmp_path / "upstream.key"
    cert_path.write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    context: ssl.SSLContext = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert_path, key_path)
    return context, cert_path


def usable_ids(*integration_ids: int) -> UsableIntegrationIds:
    """Integrations that the user turned on and can see."""
    ids = frozenset(integration_ids)
    return UsableIntegrationIds(on=ids, accessible=ids)


def _bound_tcp_socket(address: str, port: int) -> socket.socket:
    family: int = socket.AF_INET6 if ":" in address else socket.AF_INET
    sock: socket.socket = socket.socket(family, socket.SOCK_STREAM)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        if family == socket.AF_INET6:
            sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
        sock.bind((address, port))
    except BaseException:
        sock.close()
        raise
    return sock


def bind_same_port(first: str, second: str) -> tuple[socket.socket, socket.socket]:
    """Bind unconnected TCP sockets on one port for two loopback addresses.

    The kernel picks a port that is free for ``first`` only. Another process
    can hold the same port on ``second``, so pick a new port in that case.
    Rejected ports stay bound until the end so the kernel does not pick them again.
    """
    rejected: list[socket.socket] = []
    try:
        while True:
            first_socket: socket.socket = _bound_tcp_socket(first, 0)
            port: int = first_socket.getsockname()[1]
            try:
                return first_socket, _bound_tcp_socket(second, port)
            except OSError as exc:
                rejected.append(first_socket)
                if exc.errno != errno.EADDRINUSE:
                    raise
    finally:
        for sock in rejected:
            sock.close()


@pytest.fixture(autouse=True)
def _fresh_onyx_addresses(monkeypatch: pytest.MonkeyPatch) -> None:
    """Each test resolves the Onyx hosts with its own DNS stub."""
    monkeypatch.setattr(
        destination_policy, "onyx_addresses", destination_policy.OnyxAddresses()
    )
