"""Sandbox requests through a real mitmproxy with the gate addon, on real
integration rows, chats and cache: what reaches the upstream, with which key."""

from __future__ import annotations

import asyncio
import base64
import re
import secrets
import socket
import threading
from collections.abc import Generator
from concurrent.futures import Future
from pathlib import Path
from typing import Any, NamedTuple
from unittest.mock import MagicMock
from uuid import UUID, uuid4

import pytest
from sqlalchemy.orm import Session

from onyx.cache.factory import get_cache_backend
from onyx.db.enums import (
    IntegrationActionPolicyValue,
    IntegrationAuthMethod,
    IntegrationAuthMode,
    PluginInstallationPolicy,
)
from onyx.db.models import ChatSession, Integration
from onyx.integrations.connection_models import ConnectionSecret
from onyx.sandbox_proxy import approval_cache, destination_policy, server
from onyx.sandbox_proxy.addons.gate import GateAddon
from onyx.sandbox_proxy.credential_injection import CredentialInjectionDispatcher
from onyx.sandbox_proxy.destination_policy import UpstreamEventLoop
from onyx.sandbox_proxy.request_evaluator import IntegrationRequestEvaluator
from onyx.sandbox_proxy.resolvers.integration import IntegrationResolver
from onyx.sandbox_proxy.sandbox_identity.models import ResolvedSandbox
from onyx.sandbox_proxy.sandbox_identity.resolution import IdentityResolver
from onyx.server.features.sandbox.daemon_harness import command_proxy_user
from shared_configs.contextvars import POSTGRES_DEFAULT_SCHEMA
from tests.external_dependency_unit.conftest import MakeTestUser
from tests.external_dependency_unit.db.agent_sharing_helpers import (
    create_test_persona,
)
from tests.external_dependency_unit.integration_helpers import (
    delete_integrations,
    give_access,
    link_persona,
    make_openapi_integration,
    set_policy,
    turn_off_integrations,
)
from tests.external_dependency_unit.integrations.conftest import add_connection
from tests.unit.sandbox_proxy.conftest import wait_for_proxy_listener

TENANT = POSTGRES_DEFAULT_SCHEMA
_APP, _WEB, _PUBLIC = "items.test", "onyx-web.test", "public.test"
_KEY = "real-key"


class _Proxy(NamedTuple):
    port: int
    upstream_port: int
    heads: list[str]
    chat_a: UUID
    chat_b: UUID
    # Agent B holds the app; agent A does not.
    agent_a: int
    agent_b: int
    user_id: UUID
    app_id: int


@pytest.fixture
def proxy(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
    make_test_user: MakeTestUser,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> Generator[_Proxy, None, None]:
    """The real proxy for a user whose chat B links an API app with `readItem`
    Always allowed; chat A links nothing. Test hosts reach a local upstream."""
    real = socket.getaddrinfo
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda host, *a, **k: real(
            {_APP: "127.0.0.1", _PUBLIC: "127.0.0.1", _WEB: "127.0.0.2"}.get(
                host, host
            ),
            *a,
            **k,
        ),
    )
    monkeypatch.setattr(destination_policy, "is_internal", lambda _c, _a: False)
    monkeypatch.setattr(
        destination_policy, "onyx_addresses", destination_policy.OnyxAddresses()
    )
    monkeypatch.setattr(server, "ONYX_SERVER_URL", "http://api.internal:8080")
    monkeypatch.setattr(server, "WEB_DOMAIN", f"https://{_WEB}")
    monkeypatch.setattr(server, "WEBHOOK_PUBLIC_URL", f"https://{_WEB}")
    monkeypatch.setattr(server, "SANDBOX_PROXY_LISTEN_HOST", "127.0.0.1")
    monkeypatch.setattr(server, "SANDBOX_PROXY_LISTEN_PORT", 0)
    monkeypatch.setattr(server, "_MITM_CONFDIR", str(tmp_path / "mitm"))
    upstream = socket.socket()
    upstream.bind(("127.0.0.1", 0))
    upstream_port = upstream.getsockname()[1]
    user = make_test_user("gate_boundaries")
    app, _ = make_openapi_integration(
        db_session,
        openapi_schema={
            "openapi": "3.0.0",
            "info": {"title": "Items", "description": "Items", "version": "1"},
            "servers": [{"url": f"http://{_APP}:{upstream_port}"}],
            "paths": {
                "/items/{id}": {"get": {"operationId": "readItem", "summary": "Read"}}
            },
        },
        auth_mode=IntegrationAuthMode.INDIVIDUAL,
        auth_method=IntegrationAuthMethod.API_KEY,
        header_template={"X-Api-Key": "{api_key}"},
    )
    give_access(db_session, [app], installation_policy=PluginInstallationPolicy.DEFAULT)
    set_policy(db_session, app.id, "readItem", IntegrationActionPolicyValue.ALLOW)
    add_connection(db_session, app, user.id, ConnectionSecret(fields={"api_key": _KEY}))
    agents = [create_test_persona(db_session, user) for _ in range(2)]
    link_persona(db_session, agents[1].id, app.id)
    chats = [ChatSession(id=uuid4(), user_id=user.id, persona_id=a.id) for a in agents]
    db_session.add_all(chats)
    db_session.commit()
    sandbox = ResolvedSandbox(
        sandbox_id=uuid4(),
        user_id=user.id,
        tenant_id=TENANT,
        sandbox_name="sandbox-gate-boundaries",
        sandbox_ip="127.0.0.1",
    )
    # The sandbox is the test user's; chat sessions are checked for real.
    identity = IdentityResolver(ip_lookup=MagicMock())
    monkeypatch.setattr(identity, "resolve_sandbox", lambda _ip: sandbox)
    heads: list[str] = []
    port: Future[int] = Future()
    stop: Future[None] = Future()

    async def answer(
        reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        heads.append((await reader.readuntil(b"\r\n\r\n")).decode())
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok")
        await writer.drain()
        writer.close()

    async def run() -> None:
        master = server._build_mitm_master()
        master.options.update(block_global=False)
        resolver = IntegrationResolver()
        master.addons.add(
            GateAddon(
                identity=identity,
                request_evaluator=IntegrationRequestEvaluator(resolver._usable),
                cache_factory=lambda tenant: get_cache_backend(tenant_id=tenant),
                proxy_instance_id="gate-boundaries",
                credential_dispatcher=CredentialInjectionDispatcher([resolver]),
                destination_policy=server._build_destination_policy(),
                integration_resolver=resolver,
                stream_responses=False,
            )
        )
        await asyncio.start_server(answer, sock=upstream)
        task = asyncio.create_task(master.run())
        port.set_result(await wait_for_proxy_listener(master, task))
        await asyncio.wrap_future(stop)
        master.shutdown()
        await task

    thread = threading.Thread(
        target=asyncio.run, args=(run(),), kwargs={"loop_factory": UpstreamEventLoop}
    )
    thread.start()
    try:
        yield _Proxy(
            port.result(timeout=30),
            upstream_port,
            heads,
            chat_a=chats[0].id,
            chat_b=chats[1].id,
            agent_a=agents[0].id,
            agent_b=agents[1].id,
            user_id=user.id,
            app_id=app.id,
        )
    finally:
        stop.set_result(None)
        thread.join(timeout=30)
        upstream.close()
        delete_integrations(db_session, [app.id])


def _command_tag(chat_session_id: UUID, agent_id: int | None) -> str:
    """The proxy user of a new command that agent `agent_id` starts in the
    chat, as the API server sets it."""
    command_id, secret = uuid4(), secrets.token_hex(16)
    approval_cache.register_command(
        command_id,
        chat_session_id,
        secret,
        agent_id,
        get_cache_backend(tenant_id=TENANT),
    )
    return command_proxy_user(chat_session_id, command_id, secret)


def _send(
    proxy: _Proxy, host: str, tag: str | None = None, headers: str = "", **kw: Any
) -> bytes:
    """GET /items/7 on `host` (or `kw["raw"]`) through the proxy; the response."""
    target = f"{host}:{proxy.upstream_port}"
    auth = base64.b64encode(f"{tag}:x".encode()).decode()
    raw = kw.get("raw") or (
        f"GET http://{target}/items/7 HTTP/1.1\r\nHost: {kw.get('host_header', target)}\r\n"
        + (f"Proxy-Authorization: Basic {auth}\r\n" if tag else "")
        + (headers or "Connection: close\r\n")
        + "\r\n"
    )
    with socket.create_connection(("127.0.0.1", proxy.port), timeout=15) as conn:
        conn.sendall(raw.encode())
        data = b""

        def complete() -> bool:
            head, done, body = data.partition(b"\r\n\r\n")
            length = re.search(rb"content-length: *(\d+)", head, re.IGNORECASE)
            return bool(done) and len(body) >= (int(length[1]) if length else 0)

        while not complete():
            chunk = conn.recv(65536)
            if not chunk:
                raise ConnectionError(f"proxy closed mid-response: {data!r}")
            data += chunk
        return data


def test_the_sandbox_cannot_reach_the_onyx_web_domain(proxy: _Proxy) -> None:
    """A VM browser must not reach Onyx (SSO sign-in as the user) by any name."""
    web = f"{_WEB}:{proxy.upstream_port}"
    for response in (
        _send(proxy, _WEB, raw=f"CONNECT {web} HTTP/1.1\r\nHost: {web}\r\n\r\n"),
        _send(proxy, _WEB),
        _send(proxy, _PUBLIC, host_header=web),
    ):
        assert response.startswith(b"HTTP/1.1 403"), response
        assert b"destination_blocked" in response
    assert proxy.heads == []
    assert _send(proxy, _PUBLIC).startswith(b"HTTP/1.1 200")


def test_a_websocket_upgrade_on_an_api_app_is_refused(proxy: _Proxy) -> None:
    """Frames after an upgrade would carry the injected key with no check."""
    tag = _command_tag(proxy.chat_b, proxy.agent_b)
    upgrade = "Connection: Upgrade\r\nUpgrade: websocket\r\n"
    response = _send(proxy, _APP, tag, headers=upgrade)
    assert response.startswith(b"HTTP/1.1 403"), response
    assert b"policy_denied" in response
    assert proxy.heads == []
    assert _send(proxy, _APP, tag).startswith(b"HTTP/1.1 200")
    assert f"X-Api-Key: {_KEY}" in proxy.heads[0]


def test_a_command_cannot_use_the_tag_of_another_chat(proxy: _Proxy) -> None:
    """Knowing chat B's ID must not give chat A's command chat B's actions."""
    chat_a_command = _command_tag(proxy.chat_a, proxy.agent_a).partition(".")[2]
    for tag in (
        f"{proxy.chat_b}.{uuid4().hex}",
        f"{proxy.chat_b}.{uuid4().hex}.{secrets.token_hex(16)}",
        f"{proxy.chat_b}.{chat_a_command}",
    ):
        response = _send(proxy, _APP, tag)
        assert response.startswith(b"HTTP/1.1 403"), response
        assert b"no_active_session" in response
    assert proxy.heads == []
    assert _send(proxy, _APP, _command_tag(proxy.chat_b, proxy.agent_b)).startswith(
        b"HTTP/1.1 200"
    )
    assert f"X-Api-Key: {_KEY}" in proxy.heads[0]


def test_a_command_takes_the_policies_of_the_agent_that_started_it(
    proxy: _Proxy,
) -> None:
    """Agents share the chat's VM: a subagent's command in chat A uses the
    subagent's apps, and the chat's own agent gets none of them."""
    assert _send(proxy, _APP, _command_tag(proxy.chat_a, proxy.agent_b)).startswith(
        b"HTTP/1.1 200"
    )
    assert f"X-Api-Key: {_KEY}" in proxy.heads[0]
    # Agent A holds no app: its request goes out as plain egress, keyless.
    response = _send(proxy, _APP, _command_tag(proxy.chat_b, proxy.agent_a))
    assert response.startswith(b"HTTP/1.1 200"), response
    assert f"X-Api-Key: {_KEY}" not in proxy.heads[1]


def test_a_command_with_no_agent_gets_no_app(proxy: _Proxy) -> None:
    """A command registered with no agent key (an API server before agent
    keys, or an internal run) has no policies: the proxy refuses it."""
    response = _send(proxy, _APP, _command_tag(proxy.chat_b, None))
    assert response.startswith(b"HTTP/1.1 403"), response
    assert b"no_active_session" in response
    assert proxy.heads == []


def test_a_chat_tag_that_does_not_verify_is_refused_on_an_app_host(
    proxy: _Proxy, db_session: Session
) -> None:
    """A malformed or unregistered chat tag gets no app and no plain pass:
    the request to an app host is refused, also for an app that only an
    agent holds (the user turned it off)."""
    app = db_session.get(Integration, proxy.app_id)
    assert app is not None
    turn_off_integrations(db_session, proxy.user_id, [app])
    for tag in (
        f"{proxy.chat_a}.{uuid4().hex}.{secrets.token_hex(16)}",
        f"{proxy.chat_a}.not-a-command.x",
        "garbage",
    ):
        response = _send(proxy, _APP, tag)
        assert response.startswith(b"HTTP/1.1 403"), response
        assert b"no_active_session" in response
    assert proxy.heads == []
    assert _send(proxy, _PUBLIC, "garbage").startswith(b"HTTP/1.1 200")
