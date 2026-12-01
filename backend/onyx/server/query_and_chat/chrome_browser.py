"""The routes of the user's own Chrome as a chat browser (the Onyx
extension). The relay logic is in `onyx/browser_extension/relay.py`.

- POST /chat/browser/extension/token: a single-use token for the socket.
- WS /chat/browser/extension/ws: the extension's one socket. It sends a
  hello, then pings, command results, tab reports, frames and pointers; it
  gets binds, commands, screencast requests and grant ends.
- GET/DELETE /chat/sessions/{id}/browser/chrome: the chat's state and a stop.
- WS /chat/sessions/{id}/browser/chrome/ws: the read-only live preview of the
  chat's current tab, in the sandbox viewer's protocol. Close codes: 4403
  refused, 4404 chat not found.
"""

import asyncio
import base64
import time
from typing import Final
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, WebSocket, WebSocketDisconnect
from pydantic import TypeAdapter, ValidationError
from starlette.websockets import WebSocketState

from onyx.auth.permissions import require_permission
from onyx.auth.users import (
    current_user_from_extension_token,
    current_user_from_websocket_cookie,
    read_websocket_cookie_user,
)
from onyx.browser_extension import relay
from onyx.browser_extension.models import Presence
from onyx.browser_extension.tokens import issue_extension_token
from onyx.db.chat import get_owned_chat_session
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import Permission
from onyx.db.models import User
from onyx.db.users import fetch_user_by_id
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.server.query_and_chat.models import (
    ChromeBrowserState,
    ChromeGrantView,
    CommandResultMessage,
    ExtensionHello,
    ExtensionMessage,
    ExtensionTokenResponse,
    FrameMessage,
    GrantEnded,
    GrantReportMessage,
    PointerMessage,
)
from onyx.server.settings.store import load_browser_enabled
from onyx.utils.logger import setup_logger
from shared_configs.contextvars import get_current_tenant_id

logger = setup_logger()

router = APIRouter(prefix="/chat")

CLOSE_FORBIDDEN: Final = 4403
CLOSE_NOT_FOUND: Final = 4404
# A newer socket of the same installation took over.
CLOSE_REPLACED: Final = 4409
_REPLACED = (CLOSE_REPLACED, "Another connection took over.")
_HELLO_SECONDS = 10.0
_MAX_MESSAGE_BYTES = 4 << 20
_PREVIEW_POLL_SECONDS = 0.25
_SCREENCAST_ASK_SECONDS = 5.0
# How often an open preview checks the viewer's session and access again
_PREVIEW_ACCESS_CHECK_SECONDS = 5.0
_DISABLED = "Chats cannot use your Chrome in this workspace."
_EXTENSION_MESSAGE: TypeAdapter[ExtensionMessage] = TypeAdapter(ExtensionMessage)


def _check_enabled(user: User) -> None:
    if user.is_anonymous:
        raise OnyxError(OnyxErrorCode.UNAUTHORIZED, "Sign in to use your Chrome.")
    if not load_browser_enabled(chrome=True):
        raise OnyxError(OnyxErrorCode.FEATURE_DISABLED, _DISABLED)


def _check_owner(chat_session_id: UUID, user: User) -> None:
    with get_session_with_current_tenant() as db_session:
        chat = get_owned_chat_session(chat_session_id, user.id, db_session)
        if chat is None or chat.deleted or chat.incognito_record_mode is not None:
            raise OnyxError(OnyxErrorCode.NOT_FOUND, "Chat not found.")


def _check_access(chat_session_id: UUID, user: User) -> None:
    _check_enabled(user)
    _check_owner(chat_session_id, user)


@router.post("/browser/extension/token")
def create_extension_token(
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
) -> ExtensionTokenResponse:
    _check_enabled(user)
    return ExtensionTokenResponse(
        token=issue_extension_token(user.id, get_current_tenant_id())
    )


@router.get("/sessions/{chat_session_id}/browser/chrome")
def get_chrome_browser_state(
    chat_session_id: UUID,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
) -> ChromeBrowserState:
    _check_access(chat_session_id, user)
    tenant_id = get_current_tenant_id()
    grant = relay.load_grant(tenant_id, chat_session_id, user.id)
    return ChromeBrowserState(
        installations=list(relay.connected_installations(tenant_id, user.id)),
        grant=None
        if grant is None
        else ChromeGrantView(
            **grant.model_dump(),
            origins=sorted(relay.session_origins(tenant_id, chat_session_id)),
        ),
    )


@router.delete("/sessions/{chat_session_id}/browser/chrome")
def stop_chrome_browser(
    chat_session_id: UUID,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
) -> None:
    """End the chat's grant. Works while the feature is off, so a user can
    always stop."""
    _check_owner(chat_session_id, user)
    relay.end_grant(get_current_tenant_id(), user.id, chat_session_id, notify=True)


async def _close(websocket: WebSocket, code: int, reason: str) -> None:
    if websocket.application_state is WebSocketState.CONNECTED:
        try:
            await websocket.close(code=code, reason=reason)
        except RuntimeError:
            pass


async def _preview_refusal(
    websocket: WebSocket, user: User, chat_session_id: UUID
) -> tuple[int, str] | None:
    """The close for a preview whose viewer's session, setting or chat no
    longer allows it."""
    viewer = await read_websocket_cookie_user(websocket)
    if viewer is None or viewer.id != user.id:
        return CLOSE_FORBIDDEN, "Your session has ended."
    try:
        await asyncio.to_thread(_check_access, chat_session_id, viewer)
    except OnyxError as e:
        not_found = e.error_code is OnyxErrorCode.NOT_FOUND
        return (CLOSE_NOT_FOUND if not_found else CLOSE_FORBIDDEN), e.detail
    return None


@router.websocket("/sessions/{chat_session_id}/browser/chrome/ws")
async def chrome_preview_socket(
    websocket: WebSocket,
    chat_session_id: UUID,
    user: User = Depends(current_user_from_websocket_cookie),
) -> None:
    """The read-only live preview of the chat's current tab."""
    # Accepted first, so that a refusal reaches the viewer with its code.
    await websocket.accept()
    reader = asyncio.create_task(_drain(websocket))
    try:
        await _preview(websocket, user, chat_session_id, reader)
    except (WebSocketDisconnect, RuntimeError):
        pass  # The viewer left.
    finally:
        reader.cancel()
        await asyncio.gather(reader, return_exceptions=True)


async def _drain(websocket: WebSocket) -> None:
    """Read and ignore the viewer's messages until it leaves."""
    while (await websocket.receive())["type"] != "websocket.disconnect":
        pass


async def _preview(
    websocket: WebSocket,
    user: User,
    chat_session_id: UUID,
    reader: "asyncio.Task[None]",
) -> None:
    tenant_id = get_current_tenant_id()
    sent_tabs: object = None
    frame_seq = pointer_seq = 0
    size: tuple[int, int] | None = None
    next_ask = next_check = 0.0
    while not reader.done():
        if time.monotonic() >= next_check:
            refusal = await _preview_refusal(websocket, user, chat_session_id)
            if refusal is not None:
                await _close(websocket, *refusal)
                return
            if next_check == 0.0:  # The first check passed: start the protocol.
                await websocket.send_json({"type": "control", "controller": "agent"})
            next_check = time.monotonic() + _PREVIEW_ACCESS_CHECK_SECONDS
        await asyncio.to_thread(relay.mark_viewer, tenant_id, chat_session_id)
        if time.monotonic() >= next_ask:
            await asyncio.to_thread(
                relay.request_screencast, tenant_id, user.id, chat_session_id
            )
            next_ask = time.monotonic() + _SCREENCAST_ASK_SECONDS
        grant = await asyncio.to_thread(
            relay.load_grant, tenant_id, chat_session_id, user.id
        )
        # A Chrome that went away sends no more frames; show no tab.
        if grant is not None and not any(
            presence.installation_id == grant.installation_id
            for presence in await asyncio.to_thread(
                relay.connected_installations, tenant_id, user.id
            )
        ):
            grant = None
        tabs = {
            "type": "tabs",
            "tabs": [
                {
                    "id": tab.id,
                    "url": tab.url,
                    "title": tab.title,
                    "loading": False,
                    "dialog": None,
                }
                for tab in (grant.tabs if grant else [])
            ],
            "selected": grant.current if grant else None,
        }
        if tabs != sent_tabs:
            sent_tabs = tabs
            await websocket.send_json(tabs)
        if grant is None:
            await asyncio.sleep(_PREVIEW_POLL_SECONDS)
            continue
        # Only the current tab's frame and pointer show.
        frame = await asyncio.to_thread(relay.load_frame, tenant_id, chat_session_id)
        if frame and frame.seq != frame_seq and frame.tab_id == grant.current:
            frame_seq = frame.seq
            try:
                jpeg = base64.b64decode(frame.data, validate=True)
            # binascii.Error is a ValueError; non-ASCII text raises ValueError.
            except ValueError:
                logger.warning("chrome_preview_bad_frame")
            else:
                if size != (frame.width, frame.height):
                    size = (frame.width, frame.height)
                    await websocket.send_json(
                        {"type": "viewport", "width": size[0], "height": size[1]}
                    )
                await websocket.send_bytes(jpeg)
        pointer = await asyncio.to_thread(
            relay.load_pointer, tenant_id, chat_session_id
        )
        if pointer and pointer.seq != pointer_seq and pointer.tab_id == grant.current:
            pointer_seq = pointer.seq
            await websocket.send_json(
                {
                    "type": "pointer",
                    "phase": pointer.phase,
                    "x": pointer.x,
                    "y": pointer.y,
                    "sequence": pointer.seq,
                }
            )
        await asyncio.sleep(_PREVIEW_POLL_SECONDS)


def _refusal(user_id: UUID) -> tuple[int, str] | None:
    """The close for an extension socket that may no longer serve: the admin
    switch is off, or the account is no longer active."""
    if not load_browser_enabled(chrome=True):
        return CLOSE_FORBIDDEN, _DISABLED
    with get_session_with_current_tenant() as db_session:
        current = fetch_user_by_id(db_session, user_id)
        if current is None or not current.is_active:
            return CLOSE_FORBIDDEN, "This account is not active."
    return None


@router.websocket("/browser/extension/ws")
async def chrome_extension_socket(
    websocket: WebSocket,
    user: User = Depends(current_user_from_extension_token),
) -> None:
    tenant_id = get_current_tenant_id()
    await websocket.accept()
    refusal = await asyncio.to_thread(_refusal, user.id)
    if refusal is not None:
        await websocket.close(*refusal)
        return
    try:
        raw = await asyncio.wait_for(websocket.receive_text(), _HELLO_SECONDS)
        hello = ExtensionHello.model_validate_json(raw)
    except (TimeoutError, ValidationError, WebSocketDisconnect):
        await _close(websocket, 1008, "Send a hello first.")
        return
    presence = Presence(**hello.model_dump(), connection_id=uuid4().hex)
    await asyncio.to_thread(relay.claim_presence, tenant_id, user.id, presence)
    tasks: list[asyncio.Task[tuple[int, str] | None]] = []
    try:
        await websocket.send_json({"type": "welcome", "account": user.email})
        tasks = [
            asyncio.create_task(_read(websocket, tenant_id, user, presence)),
            asyncio.create_task(_pump(websocket, tenant_id, user, presence)),
        ]
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        close = done.pop().result()
        if close is not None:
            await _close(websocket, *close)
    except WebSocketDisconnect:
        pass
    except Exception:
        logger.exception("The Chrome extension socket failed")
        await _close(websocket, 1011, "Server error.")
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await asyncio.to_thread(relay.drop_presence, tenant_id, user.id, presence)


async def _read(
    websocket: WebSocket, tenant_id: str, user: User, presence: Presence
) -> tuple[int, str] | None:
    """Handle the extension's messages. Returns the close to send, or None
    when the extension left."""
    installation_id = presence.installation_id
    while True:
        try:
            raw = await websocket.receive_text()
        except WebSocketDisconnect:
            return None
        if len(raw.encode()) > _MAX_MESSAGE_BYTES:
            return 1009, "Message too large."
        try:
            message = _EXTENSION_MESSAGE.validate_json(raw)
        except ValidationError as e:
            logger.warning("Bad Chrome extension message: %s", e)
            continue
        match message:
            case CommandResultMessage():
                await asyncio.to_thread(
                    relay.push_result, tenant_id, message.command_id, message
                )
            case FrameMessage() | PointerMessage():
                await asyncio.to_thread(
                    relay.save_preview, tenant_id, user.id, installation_id, message
                )
            case GrantEnded():
                await asyncio.to_thread(
                    relay.end_grant,
                    tenant_id,
                    user.id,
                    message.chat_session_id,
                    notify=False,
                    installation_id=installation_id,
                )
            case _:  # ping or grant
                refusal = await asyncio.to_thread(_refusal, user.id)
                if refusal is not None:
                    return refusal
                if isinstance(message, GrantReportMessage):
                    if not await asyncio.to_thread(
                        relay.owns_presence, tenant_id, user.id, presence
                    ):
                        return _REPLACED
                    grant = await asyncio.to_thread(
                        relay.save_grant,
                        tenant_id,
                        user.id,
                        installation_id,
                        message.grant,
                    )
                    await websocket.send_json(
                        {
                            "type": "grant_saved" if grant else "end_grant",
                            "chat_session_id": str(message.grant.chat_session_id),
                        }
                    )
                elif await asyncio.to_thread(
                    relay.renew_presence, tenant_id, user.id, presence
                ):
                    await websocket.send_json({"type": "pong"})
                else:
                    return _REPLACED


async def _pump(
    websocket: WebSocket, tenant_id: str, user: User, presence: Presence
) -> tuple[int, str]:
    """Send this connection's queued messages as they arrive. Returns the
    close to send when the connection may no longer serve."""
    while await asyncio.to_thread(relay.owns_presence, tenant_id, user.id, presence):
        message = await asyncio.to_thread(
            relay.pop_message, tenant_id, user.id, presence
        )
        if message is None:
            continue
        refusal = await asyncio.to_thread(_refusal, user.id)
        if refusal is not None:
            return refusal
        await websocket.send_json(message)
    return _REPLACED
