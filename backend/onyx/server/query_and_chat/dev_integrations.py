"""Process-local provider lifecycle for the single-worker development API."""

import socket
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from threading import Event, Lock, Thread
from time import monotonic
from typing import Literal
from uuid import UUID

import uvicorn
from fastapi import APIRouter, Depends, FastAPI
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool
from starlette.responses import Response
from starlette.types import Receive, Scope, Send

from onyx.auth.permissions import (
    has_global_permission,
    request_token_allows,
    require_permission,
)
from onyx.db.engine.sql_engine import get_session, get_session_with_current_tenant
from onyx.db.enums import Permission
from onyx.db.models import User
from onyx.db.seeding.local_integrations import (
    can_register_local_integrations,
    has_local_registrations,
    register_local_integrations,
    remove_local_integrations,
)
from onyx.db.seeding.local_providers import PROVIDERS, build_provider_app, provider_url
from onyx.db.seeding.models import Listener, LocalEndpoint, LocalServices
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.utils.logger import setup_logger

logger = setup_logger()

_listeners: dict[UUID, Listener] = {}
_lock = Lock()


def _stop(listener: Listener) -> None:
    listener.server.should_exit = True
    listener.thread.join(timeout=10)
    if listener.thread.is_alive():
        raise RuntimeError("Local integrations did not shut down")


def _start() -> Listener:
    providers = build_provider_app()
    retired = Event()

    async def serve(scope: Scope, receive: Receive, send: Send) -> None:
        if retired.is_set() and scope["type"] == "http":
            await Response(status_code=503)(scope, receive, send)
            return
        await providers(scope, receive, send)

    config = uvicorn.Config(
        serve,
        log_config=None,
        access_log=False,
        loop="asyncio",
        timeout_graceful_shutdown=3,
        proxy_headers=False,
    )
    server = uvicorn.Server(config)
    sock = socket.socket()
    try:
        sock.bind(("127.0.0.1", 0))
        thread = Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        listener = Listener(
            port=sock.getsockname()[1], server=server, thread=thread, retired=retired
        )
        thread.start()
        deadline = monotonic() + 15
        while not server.started:
            if not thread.is_alive() or monotonic() >= deadline:
                _stop(listener)
                raise RuntimeError("Local integrations failed to start")
            thread.join(timeout=0.02)
        return listener
    except BaseException:
        sock.close()
        raise


def _teardown(user_id: UUID, db: Session) -> None:
    listener = _listeners.get(user_id)
    if listener is not None:
        # Reject calls immediately. If cleanup fails, keep the port reserved
        # until a retry retires the persisted URLs.
        listener.retired.set()
    if listener is None or listener.registered:
        remove_local_integrations(db, user_id)
    if listener is not None:
        _stop(listener)
    _listeners.pop(user_id, None)


def _shutdown() -> None:
    with _lock:
        for user_id, listener in list(_listeners.items()):
            try:
                with get_session_with_current_tenant() as db:
                    _teardown(user_id, db)
            except Exception:
                logger.exception(
                    "Failed to clean up local integrations during shutdown"
                )
                listener.retired.set()
                try:
                    _stop(listener)
                except RuntimeError:
                    logger.exception(
                        "Local provider thread did not stop during shutdown"
                    )


@asynccontextmanager
async def _lifespan(_app: FastAPI) -> AsyncIterator[None]:
    try:
        yield
    finally:
        await run_in_threadpool(_shutdown)


router = APIRouter(prefix="/integrations", include_in_schema=False, lifespan=_lifespan)
_member = require_permission(Permission.BASIC_ACCESS)


def _require_launch_access(user: User) -> None:
    permission = Permission.CREATE_INTEGRATIONS
    if not has_global_permission(user, permission) or not request_token_allows(
        permission
    ):
        raise OnyxError(
            OnyxErrorCode.INSUFFICIENT_PERMISSIONS,
            "You cannot launch local integrations.",
        )


def _status(user_id: UUID, db: Session) -> LocalServices:
    listener = _listeners.get(user_id)
    if not listener or not listener.thread.is_alive():
        return LocalServices(registered=has_local_registrations(db, user_id))
    if listener.retired.is_set():
        return LocalServices(registered=listener.registered)
    base = f"http://127.0.0.1:{listener.port}"
    return LocalServices(
        running=True,
        registered=listener.registered,
        providers=[
            LocalEndpoint(
                name=provider.name, url=provider_url(base, index), shape=provider.shape
            )
            for index, provider in enumerate(PROVIDERS)
        ],
    )


@router.get("")
def status(
    user: User = Depends(_member), db: Session = Depends(get_session)
) -> LocalServices:
    with _lock:
        result = _status(user.id, db)
        if not result.running and not result.registered:
            _require_launch_access(user)
        return result


@router.post("/{action}")
def change_services(
    action: Literal["launch", "teardown"],
    user: User = Depends(_member),
    db: Session = Depends(get_session),
) -> LocalServices:
    user_id = user.id
    if action == "launch":
        _require_launch_access(user)
    with _lock:
        if action == "teardown":
            _teardown(user_id, db)
        elif not _status(user_id, db).running:
            _teardown(user_id, db)
            listener = _start()
            try:
                if can_register_local_integrations():
                    register_local_integrations(db, user, listener.port)
                    listener.registered = True
            except Exception:
                _stop(listener)
                raise
            _listeners[user_id] = listener
        return _status(user_id, db)
