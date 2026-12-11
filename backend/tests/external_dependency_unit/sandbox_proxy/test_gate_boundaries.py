"""Requests from a sandbox through a real mitmproxy with the gate addon, on
real integration rows, chats and cache: what reaches an upstream and with
which credential."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import os
import re
import secrets
import socket
from collections.abc import Awaitable, Callable, Generator
from contextlib import suppress
from pathlib import Path
from typing import Any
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
from onyx.db.models import ChatSession, User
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
)
from tests.external_dependency_unit.integrations.conftest import add_connection
from tests.unit.sandbox_proxy.conftest import wait_for_proxy_listener

TENANT = POSTGRES_DEFAULT_SCHEMA
_APP_HOST = "items.test"
_WEB_HOST = "onyx-web.test"
_PUBLIC_HOST = "public.test"
_KEY = "real-key"
_WEBSOCKET_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


class _Upstream:
    """Records each request head, answers 200, or 101 to an Upgrade."""

    def __init__(self) -> None:
        self.heads: list[str] = []
        self.socket = socket.socket()
        self.socket.bind(("127.0.0.1", 0))
        self.port: int = self.socket.getsockname()[1]

    async def serve(self) -> asyncio.Server:
        return await asyncio.start_server(self._serve, sock=self.socket)

    async def _serve(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        try:
            head = (await reader.readuntil(b"\r\n\r\n")).decode()
            self.heads.append(head)
            key = re.search(r"sec-websocket-key: *(\S+)", head, re.IGNORECASE)
            if key is not None:
                accept = base64.b64encode(
                    hashlib.sha1((key[1] + _WEBSOCKET_GUID).encode()).digest()
                )
                writer.write(
                    b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\n"
                    b"Connection: Upgrade\r\nSec-WebSocket-Accept: "
                    + accept
                    + b"\r\n\r\n"
                )
            else:
                writer.write(
                    b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n"
                    b"Connection: close\r\n\r\nok"
                )
            await writer.drain()
        except asyncio.IncompleteReadError:
            pass
        finally:
            writer.close()
            with suppress(ConnectionError):
                await writer.wait_closed()


class _Identity(IdentityResolver):
    """The sandbox of the test user; chat sessions are checked for real."""

    def __init__(self, sandbox: ResolvedSandbox) -> None:
        self._sandbox = sandbox

    def resolve_sandbox(self, src_ip: str) -> ResolvedSandbox | None:  # noqa: ARG002
        return self._sandbox


class _Setup:
    def __init__(self, user: User, app_id: int, chat_a: UUID, chat_b: UUID) -> None:
        self.user = user
        self.app_id = app_id
        self.chat_a = chat_a
        self.chat_b = chat_b


@pytest.fixture
def upstream() -> Generator[_Upstream, None, None]:
    upstream = _Upstream()
    try:
        yield upstream
    finally:
        upstream.socket.close()


@pytest.fixture
def network(monkeypatch: pytest.MonkeyPatch) -> None:
    """The test hosts resolve to the local upstream, and the destination
    check treats it as public, as a deployed host would be."""
    real = socket.getaddrinfo

    def resolve(
        host: str | bytes | None,
        port: str | bytes | int | None,
        family: int = 0,
        type: int = 0,
        proto: int = 0,
        flags: int = 0,
    ) -> list[Any]:
        if host in {_APP_HOST, _WEB_HOST, _PUBLIC_HOST}:
            host = "127.0.0.1"
        return real(host, port, family, type, proto, flags)

    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    monkeypatch.setattr(destination_policy, "is_internal", lambda _c, _a: False)


@pytest.fixture
def setup(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
    make_test_user: MakeTestUser,
    upstream: _Upstream,
) -> Generator[_Setup, None, None]:
    """Chat B's agent links an API app whose `readItem` is Always allowed;
    chat A's agent links nothing."""
    user = make_test_user("gate_boundaries")
    app, _ = make_openapi_integration(
        db_session,
        openapi_schema={
            "openapi": "3.0.0",
            "info": {"title": "Items", "description": "Items", "version": "1"},
            "servers": [{"url": f"http://{_APP_HOST}:{upstream.port}"}],
            "paths": {
                "/items/{id}": {"get": {"operationId": "readItem", "summary": "Read"}}
            },
        },
        auth_mode=IntegrationAuthMode.INDIVIDUAL,
        auth_method=IntegrationAuthMethod.API_KEY,
        header_template={"X-Api-Key": "{api_key}"},
    )
    try:
        give_access(
            db_session, [app], installation_policy=PluginInstallationPolicy.DEFAULT
        )
        set_policy(db_session, app.id, "readItem", IntegrationActionPolicyValue.ALLOW)
        add_connection(
            db_session, app, user.id, ConnectionSecret(fields={"api_key": _KEY})
        )
        agent_b = create_test_persona(db_session, user)
        link_persona(db_session, agent_b.id, app.id)
        agent_a = create_test_persona(db_session, user)
        chats = [
            ChatSession(id=uuid4(), user_id=user.id, persona_id=agent.id)
            for agent in (agent_a, agent_b)
        ]
        db_session.add_all(chats)
        db_session.commit()
        yield _Setup(user, app.id, chats[0].id, chats[1].id)
    finally:
        delete_integrations(db_session, [app.id])


def _command_tag(chat_session_id: UUID) -> str:
    """The proxy user of a new command of the chat, as the API server sets it."""
    command_id, secret = uuid4(), secrets.token_hex(16)
    approval_cache.register_command(
        command_id, chat_session_id, secret, get_cache_backend(tenant_id=TENANT)
    )
    return command_proxy_user(chat_session_id, command_id, secret)


def _proxy_auth(tag: str) -> str:
    return "Basic " + base64.b64encode(f"{tag}:x".encode()).decode()


async def _send(port: int, head: str) -> bytes:
    """The response head, and its body when the head gives its length."""
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    try:
        writer.write(head.encode())
        await writer.drain()
        response = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 15)
        for line in response.decode().lower().split("\r\n"):
            name, _, value = line.partition(":")
            if name == "content-length":
                body = reader.readexactly(int(value))
                return response + await asyncio.wait_for(body, 15)
        return response
    finally:
        writer.close()
        with suppress(ConnectionError):
            await writer.wait_closed()


def _run_proxy(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    user: User,
    upstream: _Upstream,
    exercise: Callable[[int], Awaitable[None]],
) -> None:
    """Run the proxy as `server.main` builds it, with this user's sandbox."""
    monkeypatch.setattr(server, "SANDBOX_PROXY_LISTEN_HOST", "127.0.0.1")
    monkeypatch.setattr(server, "SANDBOX_PROXY_LISTEN_PORT", 0)
    monkeypatch.setattr(server, "_MITM_CONFDIR", str(tmp_path / "mitm"))
    sandbox = ResolvedSandbox(
        sandbox_id=uuid4(),
        user_id=user.id,
        tenant_id=TENANT,
        sandbox_name="sandbox-gate-boundaries",
        sandbox_ip="127.0.0.1",
    )

    async def run() -> None:
        master = server._build_mitm_master()
        master.options.update(block_global=False)
        resolver = IntegrationResolver()
        master.addons.add(
            GateAddon(
                identity=_Identity(sandbox),
                request_evaluator=IntegrationRequestEvaluator(resolver._usable),
                cache_factory=lambda tenant: get_cache_backend(tenant_id=tenant),
                proxy_instance_id="gate-boundaries",
                credential_dispatcher=CredentialInjectionDispatcher([resolver]),
                destination_policy=server._build_destination_policy(),
                integration_resolver=resolver,
                stream_responses=False,
            )
        )
        upstream_server = await upstream.serve()
        task = asyncio.create_task(master.run())
        try:
            await exercise(await wait_for_proxy_listener(master, task))
        finally:
            master.shutdown()
            await task
            upstream_server.close()

    asyncio.run(run(), loop_factory=UpstreamEventLoop)


@pytest.mark.usefixtures("network")
def test_the_sandbox_cannot_reach_the_onyx_web_domain(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    setup: _Setup,
    upstream: _Upstream,
) -> None:
    """A browser in the VM could sign in to Onyx with SSO and call its API
    as the user. Each way to name the web domain is refused before any byte
    reaches it; other public hosts stay reachable."""
    web = f"{_WEB_HOST}:{upstream.port}"
    monkeypatch.setattr(server, "ONYX_SERVER_URL", "http://api.internal:8080")
    monkeypatch.setattr(server, "WEB_DOMAIN", f"https://{_WEB_HOST}", raising=False)

    async def exercise(port: int) -> None:
        connect = await _send(port, f"CONNECT {web} HTTP/1.1\r\nHost: {web}\r\n\r\n")
        plain = await _send(
            port,
            f"GET http://{web}/api/me HTTP/1.1\r\nHost: {web}\r\n"
            "Connection: close\r\n\r\n",
        )
        fronted = await _send(
            port,
            f"GET http://{_PUBLIC_HOST}:{upstream.port}/api/me HTTP/1.1\r\n"
            f"Host: {web}\r\nConnection: close\r\n\r\n",
        )
        for response in (connect, plain, fronted):
            assert response.startswith(b"HTTP/1.1 403"), response
            assert b"destination_blocked" in response
        assert upstream.heads == []

        other = await _send(
            port,
            f"GET http://{_PUBLIC_HOST}:{upstream.port}/ HTTP/1.1\r\n"
            f"Host: {_PUBLIC_HOST}:{upstream.port}\r\nConnection: close\r\n\r\n",
        )
        assert other.startswith(b"HTTP/1.1 200"), other

    _run_proxy(tmp_path, monkeypatch, setup.user, upstream, exercise)


@pytest.mark.usefixtures("network")
def test_a_websocket_upgrade_on_an_api_app_is_refused(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    setup: _Setup,
    upstream: _Upstream,
) -> None:
    """After an upgrade, frames go out with the injected key and no policy
    check, so the gate refuses an Upgrade on a matched app request, even on
    an Always allowed action. The same request without Upgrade goes out."""
    target = f"{_APP_HOST}:{upstream.port}"
    tag = _command_tag(setup.chat_b)

    async def exercise(port: int) -> None:
        upgrade = await _send(
            port,
            f"GET http://{target}/items/7 HTTP/1.1\r\nHost: {target}\r\n"
            f"Proxy-Authorization: {_proxy_auth(tag)}\r\n"
            "Connection: Upgrade\r\nUpgrade: websocket\r\n"
            "Sec-WebSocket-Version: 13\r\n"
            f"Sec-WebSocket-Key: {base64.b64encode(os.urandom(16)).decode()}\r\n\r\n",
        )
        assert upgrade.startswith(b"HTTP/1.1 403"), upgrade
        assert b"policy_denied" in upgrade
        assert upstream.heads == []

        plain = await _send(
            port,
            f"GET http://{target}/items/7 HTTP/1.1\r\nHost: {target}\r\n"
            f"Proxy-Authorization: {_proxy_auth(tag)}\r\n"
            "Connection: close\r\n\r\n",
        )
        assert plain.startswith(b"HTTP/1.1 200"), plain
        assert len(upstream.heads) == 1
        assert f"X-Api-Key: {_KEY}" in upstream.heads[0]

    _run_proxy(tmp_path, monkeypatch, setup.user, upstream, exercise)


@pytest.mark.usefixtures("network")
def test_a_command_cannot_use_the_tag_of_another_chat(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    setup: _Setup,
    upstream: _Upstream,
) -> None:
    """A command of chat A that knows chat B's ID sends chat B's tag with a
    command of its own, or with the command of chat A. It must not get chat
    B's Always allowed action with the user's key. A command that the API
    server started for chat B gets it."""
    target = f"{_APP_HOST}:{upstream.port}"
    chat_a_command = _command_tag(setup.chat_a).split(".")
    forged = [
        f"{setup.chat_b}.{uuid4().hex}",
        f"{setup.chat_b}.{uuid4().hex}.{secrets.token_hex(16)}",
        ".".join([str(setup.chat_b), *chat_a_command[1:]]),
    ]

    def get(tag: str) -> str:
        return (
            f"GET http://{target}/items/7 HTTP/1.1\r\nHost: {target}\r\n"
            f"Proxy-Authorization: {_proxy_auth(tag)}\r\n"
            "Connection: close\r\n\r\n"
        )

    async def exercise(port: int) -> None:
        for tag in forged:
            response = await _send(port, get(tag))
            assert response.startswith(b"HTTP/1.1 403"), response
            assert b"no_active_session" in response
        assert upstream.heads == []

        response = await _send(port, get(_command_tag(setup.chat_b)))
        assert response.startswith(b"HTTP/1.1 200"), response
        assert f"X-Api-Key: {_KEY}" in upstream.heads[0]

    _run_proxy(tmp_path, monkeypatch, setup.user, upstream, exercise)
