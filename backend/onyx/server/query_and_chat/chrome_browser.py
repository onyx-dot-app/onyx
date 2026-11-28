"""The routes of the user's own Chrome as a chat browser (the Onyx
extension). The relay logic is in `onyx/browser_extension/relay.py`.

- POST /chat/browser/extension/token: a single-use token for the socket.
- WS /chat/browser/extension/ws: the extension's one socket. It sends a
  hello, then pings, command results and tab reports; it gets binds,
  commands and grant ends.
- GET/DELETE /chat/sessions/{id}/browser/chrome: the chat's state and a stop.
  The turn binds the chat (`process_message.py`); the user approves sites in
  the chat.
- WS /chat/sessions/{id}/browser/chrome/ws: the read-only live preview of the
  chat's current tab, in the sandbox viewer's protocol. Close codes: 4403
  feature off, 4404 chat not found.
"""

import asyncio
import base64
import json
import time
from typing import Final
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, WebSocket, WebSocketDisconnect
from pydantic import ValidationError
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
_HELLO_SECONDS = 10.0
_MAX_MESSAGE_BYTES = 4 << 20
# The preview checks the viewer's state this often, and asks the extension for
# frames this often.
_PREVIEW_POLL_SECONDS = 0.25
_SCREENCAST_ASK_SECONDS = 5.0
# How often an open preview checks the viewer's session and access again
_PREVIEW_ACCESS_CHECK_SECONDS = 5.0
_DISABLED = "Chats cannot use your Chrome in this workspace."


def _check_enabled(user: User) -> None:
    if user.is_anonymous:
        raise OnyxError(OnyxErrorCode.UNAUTHORIZED, "Sign in to use your Chrome.")
    if not load_browser_enabled(chrome=True):
        raise OnyxError(OnyxErrorCode.FEATURE_DISABLED, _DISABLED)


def _owned_chat_title(chat_session_id: UUID, user: User) -> str:
    with get_session_with_current_tenant() as db_session:
        chat = get_owned_chat_session(chat_session_id, user.id, db_session)
        if chat is None or chat.deleted or chat.incognito_record_mode is not None:
            raise OnyxError(OnyxErrorCode.NOT_FOUND, "Chat not found.")
        return chat.description or "Untitled chat"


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
    _check_enabled(user)
    _owned_chat_title(chat_session_id, user)
    tenant_id = get_current_tenant_id()
    grant = relay.load_grant(tenant_id, chat_session_id, user.id)
    return ChromeBrowserState(
        installations=list(relay.connected_installations(tenant_id, user.id)),
        grant=None
        if grant is None
        else ChromeGrantView(
            tabs=grant.tabs,
            current=grant.current,
            # "Approve once" sites last only for their turn, so only the
            # chat's approvals count here.
            origins=sorted(relay.session_origins(tenant_id, chat_session_id)),
            expires_at=grant.expires_at,
            side_panel=grant.side_panel,
        ),
    )


@router.delete("/sessions/{chat_session_id}/browser/chrome")
def stop_chrome_browser(
    chat_session_id: UUID,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
) -> None:
    """End the chat's grant. Works while the feature is off, so a user can
    always stop."""
    _owned_chat_title(chat_session_id, user)
    relay.end_grant(get_current_tenant_id(), user.id, chat_session_id, notify=True)


@router.websocket("/sessions/{chat_session_id}/browser/chrome/ws")
async def chrome_preview_socket(
    websocket: WebSocket,
    chat_session_id: UUID,
    user: User = Depends(current_user_from_websocket_cookie),
) -> None:
    """The read-only live preview of the chat's current tab."""
    # Accepted first, so that a refusal reaches the viewer with its code.
    await websocket.accept()
    try:
        await asyncio.to_thread(_check_preview_access, chat_session_id, user)
    except OnyxError as e:
        await _close_refused(websocket, e)
        return
    reader = asyncio.create_task(_drain(websocket))
    try:
        await _preview(websocket, user, chat_session_id, reader)
    except (WebSocketDisconnect, RuntimeError):
        # The viewer left.
        pass
    finally:
        reader.cancel()
        await asyncio.gather(reader, return_exceptions=True)


def _check_preview_access(chat_session_id: UUID, user: User) -> None:
    _check_enabled(user)
    _owned_chat_title(chat_session_id, user)


async def _close_refused(websocket: WebSocket, e: OnyxError) -> None:
    code = (
        CLOSE_NOT_FOUND if e.error_code is OnyxErrorCode.NOT_FOUND else CLOSE_FORBIDDEN
    )
    await _close(websocket, code, e.detail)


async def _still_allowed(
    websocket: WebSocket, user: User, chat_session_id: UUID
) -> OnyxError | None:
    """Check the viewer's session, the setting and the chat again; returns
    the error that ends the preview."""
    viewer = await read_websocket_cookie_user(websocket)
    if viewer is None or viewer.id != user.id:
        return OnyxError(OnyxErrorCode.UNAUTHENTICATED, "Your session has ended.")
    try:
        await asyncio.to_thread(_check_preview_access, chat_session_id, viewer)
    except OnyxError as e:
        return e
    return None


async def _drain(websocket: WebSocket) -> None:
    """Read and ignore the viewer's messages until it leaves."""
    while True:
        message = await websocket.receive()
        if message["type"] == "websocket.disconnect":
            return


def _decode_frame(data: str) -> bytes | None:
    """The frame's JPEG; None for data that is not base64, which is skipped."""
    try:
        return base64.b64decode(data, validate=True)
    # binascii.Error is a ValueError; non-ASCII text raises ValueError itself.
    except ValueError:
        logger.warning("chrome_preview_bad_frame")
        return None


async def _preview(
    websocket: WebSocket,
    user: User,
    chat_session_id: UUID,
    reader: "asyncio.Task[None]",
) -> None:
    tenant_id = get_current_tenant_id()
    await websocket.send_json({"type": "control", "controller": "agent"})
    tabs: object = None
    frame_seq = 0
    pointer_seq = 0
    size: tuple[int, int] | None = None
    next_ask = 0.0
    next_check = time.monotonic() + _PREVIEW_ACCESS_CHECK_SECONDS
    while not reader.done():
        if time.monotonic() >= next_check:
            refusal = await _still_allowed(websocket, user, chat_session_id)
            if refusal is not None:
                await _close_refused(websocket, refusal)
                return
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
        shown = (
            {"type": "tabs", "tabs": [], "selected": None}
            if grant is None
            else {
                "type": "tabs",
                "tabs": [
                    {
                        "id": tab.id,
                        "url": tab.url,
                        "title": tab.title,
                        "loading": False,
                        "dialog": None,
                    }
                    for tab in grant.tabs
                ],
                "selected": grant.current,
            }
        )
        if shown != tabs:
            tabs = shown
            await websocket.send_json(shown)
        frame = await asyncio.to_thread(relay.load_frame, tenant_id, chat_session_id)
        if (
            frame is not None
            and frame.seq != frame_seq
            and grant is not None
            and frame.tab_id == grant.current
        ):
            frame_seq = frame.seq
            jpeg = _decode_frame(frame.data)
            if jpeg is not None:
                if size != (frame.width, frame.height):
                    size = (frame.width, frame.height)
                    await websocket.send_json(
                        {
                            "type": "viewport",
                            "width": frame.width,
                            "height": frame.height,
                        }
                    )
                await websocket.send_bytes(jpeg)
        pointer = await asyncio.to_thread(
            relay.load_pointer, tenant_id, chat_session_id
        )
        if (
            pointer is not None
            and pointer.seq != pointer_seq
            and grant is not None
            and pointer.tab_id == grant.current
        ):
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


@router.websocket("/browser/extension/ws")
async def chrome_extension_socket(
    websocket: WebSocket,
    user: User = Depends(current_user_from_extension_token),
) -> None:
    tenant_id = get_current_tenant_id()
    await websocket.accept()
    refusal = await asyncio.to_thread(_refusal, user.id)
    if refusal is not None:
        await websocket.close(code=refusal[0], reason=refusal[1])
        return
    try:
        raw = await asyncio.wait_for(websocket.receive_text(), _HELLO_SECONDS)
        hello = ExtensionHello.model_validate_json(raw)
    except (TimeoutError, ValidationError, WebSocketDisconnect):
        await _close(websocket, 1008, "Send a hello first.")
        return
    presence = Presence(
        installation_id=hello.installation_id,
        connection_id=uuid4().hex,
        label=hello.label,
        version=hello.version,
    )
    await asyncio.to_thread(relay.claim_presence, tenant_id, user.id, presence)
    reader: asyncio.Task[tuple[int, str] | None] | None = None
    pump: asyncio.Task[tuple[int, str]] | None = None
    try:
        await websocket.send_json({"type": "welcome", "account": user.email})
        reader = asyncio.create_task(_read(websocket, tenant_id, user, presence))
        pump = asyncio.create_task(_pump(websocket, tenant_id, user, presence))
        await asyncio.wait({reader, pump}, return_when=asyncio.FIRST_COMPLETED)
        close = reader.result() if reader.done() else pump.result()
        if close is not None:
            await _close(websocket, *close)
    except WebSocketDisconnect:
        pass
    except Exception:
        logger.exception("The Chrome extension socket failed")
        await _close(websocket, 1011, "Server error.")
    finally:
        tasks = [task for task in (reader, pump) if task is not None]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await asyncio.to_thread(relay.drop_presence, tenant_id, user.id, presence)


def _refusal(user_id: UUID) -> tuple[int, str] | None:
    """The close for a socket that may no longer serve: the admin switch is
    off, or the account is no longer active."""
    if not load_browser_enabled(chrome=True):
        return CLOSE_FORBIDDEN, _DISABLED
    with get_session_with_current_tenant() as db_session:
        current = fetch_user_by_id(db_session, user_id)
        if current is None or not current.is_active:
            return CLOSE_FORBIDDEN, "This account is not active."
    return None


async def _close(websocket: WebSocket, code: int, reason: str) -> None:
    if websocket.application_state is WebSocketState.CONNECTED:
        try:
            await websocket.close(code=code, reason=reason)
        except RuntimeError:
            pass


async def _read(
    websocket: WebSocket, tenant_id: str, user: User, presence: Presence
) -> tuple[int, str] | None:
    """Handle the extension's messages. Returns the close to send, or None
    when the extension left."""
    while True:
        try:
            raw = await websocket.receive_text()
        except WebSocketDisconnect:
            return None
        if len(raw.encode()) > _MAX_MESSAGE_BYTES:
            return 1009, "Message too large."
        try:
            message = json.loads(raw)
            kind = message.get("type") if isinstance(message, dict) else None
            match kind:
                case "ping":
                    refusal = await asyncio.to_thread(_refusal, user.id)
                    if refusal is not None:
                        return refusal
                    renewed = await asyncio.to_thread(
                        relay.renew_presence, tenant_id, user.id, presence
                    )
                    if not renewed:
                        return CLOSE_REPLACED, "Another connection took over."
                    await websocket.send_json({"type": "pong"})
                case "result":
                    result = CommandResultMessage.model_validate(message)
                    await asyncio.to_thread(
                        relay.push_result,
                        tenant_id,
                        result.command_id,
                        result,
                    )
                case "grant":
                    report = GrantReportMessage.model_validate(message).grant
                    refusal = await asyncio.to_thread(_refusal, user.id)
                    if refusal is not None:
                        return refusal
                    if not await asyncio.to_thread(
                        relay.owns_presence, tenant_id, user.id, presence
                    ):
                        return CLOSE_REPLACED, "Another connection took over."
                    grant = await asyncio.to_thread(
                        relay.save_grant,
                        tenant_id,
                        user.id,
                        presence.installation_id,
                        report,
                    )
                    await websocket.send_json(
                        {
                            "type": "grant_saved" if grant else "end_grant",
                            "chat_session_id": str(report.chat_session_id),
                        }
                    )
                case "frame":
                    frame = FrameMessage.model_validate(message)
                    await asyncio.to_thread(
                        relay.save_frame,
                        tenant_id,
                        user.id,
                        presence.installation_id,
                        frame,
                    )
                case "pointer":
                    pointer = PointerMessage.model_validate(message)
                    await asyncio.to_thread(
                        relay.save_pointer,
                        tenant_id,
                        user.id,
                        presence.installation_id,
                        pointer,
                    )
                case "grant_ended":
                    ended = GrantEnded.model_validate(message)
                    await asyncio.to_thread(
                        relay.end_grant,
                        tenant_id,
                        user.id,
                        ended.chat_session_id,
                        notify=False,
                        installation_id=presence.installation_id,
                    )
                case _:
                    logger.warning("Unknown Chrome extension message %r", kind)
        except (json.JSONDecodeError, ValidationError) as e:
            logger.warning("Bad Chrome extension message: %s", e)


async def _pump(
    websocket: WebSocket, tenant_id: str, user: User, presence: Presence
) -> tuple[int, str]:
    """Send this connection's queued messages as they arrive. Returns the
    close to send when the connection may no longer serve."""
    while True:
        if not await asyncio.to_thread(
            relay.owns_presence, tenant_id, user.id, presence
        ):
            return CLOSE_REPLACED, "Another connection took over."
        message = await asyncio.to_thread(
            relay.pop_message, tenant_id, user.id, presence
        )
        if message is None:
            continue
        refusal = await asyncio.to_thread(_refusal, user.id)
        if refusal is not None:
            return refusal
        await websocket.send_json(message)
