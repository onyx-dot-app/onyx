"""The routes of the user's own Chrome as a chat browser (the Onyx
extension). The relay logic is in `onyx/browser_extension/relay.py`.

- POST /chat/browser/extension/token: a single-use token for the socket.
- WS /chat/browser/extension/ws: the extension's one socket. It sends a
  hello, then pings, command results, tab reports and grant ends; it gets
  binds, commands, tab shows and grant ends.
- GET/PUT/DELETE /chat/sessions/{id}/browser/chrome: the chat's state, its
  "Your Chrome" switch, and a stop. A stop turns the switch off.
- POST /chat/sessions/{id}/browser/chrome/show: bring the chat's current tab
  to the front of the user's Chrome.
"""

import asyncio
from typing import Final
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, WebSocket, WebSocketDisconnect
from pydantic import TypeAdapter, ValidationError
from starlette.websockets import WebSocketState

from onyx.auth.permissions import require_permission
from onyx.auth.users import (
    current_user_from_extension_token,
)
from onyx.browser_extension import relay
from onyx.browser_extension.models import Installation, Presence
from onyx.browser_extension.tokens import issue_extension_token
from onyx.db.chat import get_owned_chat_session, set_chat_session_use_chrome
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import Permission
from onyx.db.models import User
from onyx.db.scheduled_task import get_run_of_chat_session
from onyx.db.users import fetch_user_by_id
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.server.query_and_chat.models import (
    ChromeBrowserState,
    ChromeGrantView,
    ChromeSwitchRequest,
    CommandResultMessage,
    ExtensionHello,
    ExtensionMessage,
    ExtensionTokenResponse,
    GrantEnded,
    GrantReportMessage,
)
from onyx.server.settings.store import load_browser_enabled
from onyx.utils.logger import setup_logger
from shared_configs.contextvars import get_current_tenant_id

logger = setup_logger()

router = APIRouter(prefix="/chat")

CLOSE_FORBIDDEN: Final = 4403
# A newer socket of the same installation took over.
CLOSE_REPLACED: Final = 4409
_REPLACED = (CLOSE_REPLACED, "Another connection took over.")
_HELLO_SECONDS = 10.0
_MAX_MESSAGE_BYTES = 4 << 20
_DISABLED = "Chats cannot use your Chrome in this workspace."
_EXTENSION_MESSAGE: TypeAdapter[ExtensionMessage] = TypeAdapter(ExtensionMessage)


def _check_enabled(user: User) -> None:
    if user.is_anonymous:
        raise OnyxError(OnyxErrorCode.UNAUTHORIZED, "Sign in to use your Chrome.")
    if not load_browser_enabled(chrome=True):
        raise OnyxError(OnyxErrorCode.FEATURE_DISABLED, _DISABLED)


def _check_owner(chat_session_id: UUID, user: User) -> bool | None:
    """Returns the chat's "Your Chrome" switch."""
    with get_session_with_current_tenant() as db_session:
        chat = get_owned_chat_session(chat_session_id, user.id, db_session)
        if chat is None or chat.deleted or chat.incognito_record_mode is not None:
            raise OnyxError(OnyxErrorCode.NOT_FOUND, "Chat not found.")
        return chat.use_chrome


def _check_access(chat_session_id: UUID, user: User) -> bool | None:
    _check_enabled(user)
    return _check_owner(chat_session_id, user)


def _turn_off(chat_session_id: UUID, user_id: UUID) -> None:
    with get_session_with_current_tenant() as db_session:
        set_chat_session_use_chrome(db_session, chat_session_id, user_id, False)


@router.post("/browser/extension/token")
def create_extension_token(
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
) -> ExtensionTokenResponse:
    _check_enabled(user)
    return ExtensionTokenResponse(
        token=issue_extension_token(user.id, get_current_tenant_id())
    )


@router.get("/browser/chrome/installations")
def list_chrome_installations(
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
) -> list[Installation]:
    """The user's Chrome installations that are connected now, for a chat
    that does not exist yet."""
    _check_enabled(user)
    return [
        Installation.model_validate(presence.model_dump())
        for presence in relay.connected_installations(get_current_tenant_id(), user.id)
    ]


@router.get("/sessions/{chat_session_id}/browser/chrome")
def get_chrome_browser_state(
    chat_session_id: UUID,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
) -> ChromeBrowserState:
    _check_enabled(user)
    with get_session_with_current_tenant() as db_session:
        chat = get_owned_chat_session(chat_session_id, user.id, db_session)
        if chat is None or chat.deleted or chat.incognito_record_mode is not None:
            raise OnyxError(OnyxErrorCode.NOT_FOUND, "Chat not found.")
        scheduled_run = (
            get_run_of_chat_session(db_session, chat_session_id, user.id) is not None
        )
        use_chrome = False if scheduled_run else chat.use_chrome
    tenant_id = get_current_tenant_id()
    grant = (
        None if scheduled_run else relay.load_grant(tenant_id, chat_session_id, user.id)
    )
    return ChromeBrowserState(
        use_chrome=use_chrome,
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
    """End the chat's grant and turn its switch off. Works while the feature
    is off, so a user can always stop."""
    _check_owner(chat_session_id, user)
    _turn_off(chat_session_id, user.id)
    relay.end_grant(get_current_tenant_id(), user.id, chat_session_id, notify=True)
    # The last write: a turn that saved "on" before the end was recorded
    # loses to it, and one that saves after the end sees the end and saves
    # "off" itself.
    _turn_off(chat_session_id, user.id)


@router.put("/sessions/{chat_session_id}/browser/chrome")
def set_chrome_switch(
    chat_session_id: UUID,
    request: ChromeSwitchRequest,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
) -> None:
    """Set the chat's "Your Chrome" switch; the next turn binds Chrome. Off
    also ends the chat's access, and works while the feature is off."""
    if not request.use_chrome:
        stop_chrome_browser(chat_session_id, user)
        return
    _check_access(chat_session_id, user)
    with get_session_with_current_tenant() as db_session:
        # Nobody watches an automation run, so its chat never uses Chrome.
        if get_run_of_chat_session(db_session, chat_session_id, user.id):
            raise OnyxError(
                OnyxErrorCode.INVALID_INPUT,
                "An automation's chat uses the sandbox browser.",
            )
        set_chat_session_use_chrome(db_session, chat_session_id, user.id, True)


@router.post("/sessions/{chat_session_id}/browser/chrome/show")
def show_chrome_tab(
    chat_session_id: UUID,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
) -> None:
    _check_access(chat_session_id, user)
    if not relay.show_tab(get_current_tenant_id(), user.id, chat_session_id):
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "The chat has no tab in your Chrome.")


async def _close(websocket: WebSocket, code: int, reason: str) -> None:
    if websocket.application_state is WebSocketState.CONNECTED:
        try:
            await websocket.close(code=code, reason=reason)
        except RuntimeError:
            pass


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
        # The reader's close (a refusal) wins over a pump error at the same time
        close = (tasks[0] if tasks[0] in done else done.pop()).result()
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
            # Without the input: the message may hold page data
            logger.warning(
                "Bad Chrome extension message: %s",
                [(error["loc"], error["type"]) for error in e.errors()],
            )
            continue
        match message:
            case CommandResultMessage():
                await asyncio.to_thread(
                    relay.push_result, tenant_id, message.command_id, message
                )
            case GrantEnded():
                # A stop in Chrome turns the chat's switch off too.
                if await asyncio.to_thread(
                    relay.end_grant,
                    tenant_id,
                    user.id,
                    message.chat_session_id,
                    notify=False,
                    installation_id=installation_id,
                ):
                    await asyncio.to_thread(_turn_off, message.chat_session_id, user.id)
                    # A turn that read the switch before it went off can
                    # bind again in between: end that grant too.
                    await asyncio.to_thread(
                        relay.end_grant,
                        tenant_id,
                        user.id,
                        message.chat_session_id,
                        notify=True,
                    )
                    # The last write, as in the stop from Onyx
                    await asyncio.to_thread(_turn_off, message.chat_session_id, user.id)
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
