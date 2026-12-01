"""The relay between chat turns and the user's Chrome (the Onyx extension).

The extension keeps one websocket open to an API server
(`server/query_and_chat/chrome_browser.py`). A chat turn can run on another
server, so the two meet in the cache:

- Presence: each connected installation renews `presence` while its socket
  lives. A newer socket of the installation replaces the old one.
- Commands: a turn pushes onto the `commands` list of the installation's
  current connection, with a deadline; the server that holds that socket pops
  and sends them, and pushes the answer onto `result:{command_id}`.
- Grants: a turn binds a chat to one installation (`bind_chat`). The user
  approves sites in the chat; each command carries the sites that the chat
  may use now, and the extension enforces them. One installation serves one
  chat at a time. Grant changes of a chat run under the chat's lock, so a
  late tab report cannot bring back a grant that Stop ended.
"""

import json
import time
from urllib.parse import urlsplit
from uuid import UUID, uuid4

from pydantic import BaseModel, JsonValue, ValidationError

from onyx.browser_extension.models import (
    ChromeGrant,
    CommandResult,
    FrameReport,
    GrantReport,
    GrantTab,
    PointerReport,
    Presence,
)
from onyx.cache.factory import get_cache_backend
from onyx.cache.interface import CacheBackend, CacheLock
from onyx.chat.run_store import response_is_running
from onyx.db.engine.sql_engine import get_session_with_tenant
from onyx.db.integration_policy import get_session_granted_actions
from onyx.llm.cancellation import current_cancellation
from onyx.tools.models import ToolApprovalDetails
from onyx.tools.tool_implementations.sandbox.browser_tools import BrowserBackend
from onyx.tools.tool_implementations.sandbox.errors import tool_error
from onyx.tools.tool_implementations.sandbox.models import BrowserTarget
from onyx.utils.logger import setup_logger

logger = setup_logger()

# The extension pings every 20 s; two lost pings end its presence.
PRESENCE_SECONDS = 45
_INSTALLATIONS_SECONDS = 24 * 3600
REQUEST_SECONDS = 300
_RESULT_SECONDS = 120
# Longest grant that the extension offers.
MAX_GRANT_SECONDS = 8 * 3600
# One poll of a list; the turn checks its cancel signal between polls.
_POLL_SECONDS = 1
_GRANT_LOCK_SECONDS = 10
MAX_INSTALLATIONS = 20
_VIEWER_SECONDS = 10
_FRAME_SECONDS = 30
_POINTER_SECONDS = 10
_SCREENCAST_SECONDS = 10


def _key(*parts: object) -> str:
    return ":".join(["chrome_browser", *map(str, parts)])


def _commands_key(user_id: UUID, presence: Presence) -> str:
    return _key("commands", user_id, presence.installation_id, presence.connection_id)


def _cache(tenant_id: str) -> CacheBackend:
    return get_cache_backend(tenant_id=tenant_id)


def _grant_lock(cache: CacheBackend, chat_session_id: UUID) -> CacheLock:
    return cache.lock(_key("grant_lock", chat_session_id), timeout=_GRANT_LOCK_SECONDS)


def _load[ModelT: BaseModel](
    cache: CacheBackend, key: str, model: type[ModelT]
) -> ModelT | None:
    raw = cache.get(key)
    if raw is None:
        return None
    try:
        return model.model_validate_json(raw)
    except ValidationError:
        logger.warning("Dropping a bad cache value at %s", key)
        cache.delete(key)
        return None


def _presence(
    cache: CacheBackend, user_id: UUID, installation_id: UUID
) -> Presence | None:
    return _load(cache, _key("presence", user_id, installation_id), Presence)


# ---- presence ----


def _add_installation(
    cache: CacheBackend, user_id: UUID, installation_id: UUID
) -> None:
    installations = _key("installations", user_id)
    cache.set_add(installations, str(installation_id))
    cache.expire(installations, _INSTALLATIONS_SECONDS)


def renew_presence(tenant_id: str, user_id: UUID, presence: Presence) -> bool:
    """Renew the installation's presence for this connection. False when a
    newer connection of the installation took it over."""
    cache = _cache(tenant_id)
    key = _key("presence", user_id, presence.installation_id)
    value = presence.model_dump_json()
    # Compare and set, so a newer connection's claim is never overwritten.
    current = cache.get(key)
    if current is None:
        renewed = cache.set_if_absent(key, value, ex=PRESENCE_SECONDS)
    else:
        owner = _load(cache, key, Presence)
        renewed = (
            owner is not None
            and owner.connection_id == presence.connection_id
            and cache.replace_if_value(key, current, value, ex=PRESENCE_SECONDS)
        )
    if renewed:
        _add_installation(cache, user_id, presence.installation_id)
    return renewed


def claim_presence(tenant_id: str, user_id: UUID, presence: Presence) -> None:
    """Make this connection the installation's one connection."""
    cache = _cache(tenant_id)
    cache.set(
        _key("presence", user_id, presence.installation_id),
        presence.model_dump_json(),
        ex=PRESENCE_SECONDS,
    )
    _add_installation(cache, user_id, presence.installation_id)


def owns_presence(tenant_id: str, user_id: UUID, presence: Presence) -> bool:
    """False when a newer connection of the installation took it over. A
    lapsed presence still belongs to its connection until another claims it."""
    current = _presence(_cache(tenant_id), user_id, presence.installation_id)
    return current is None or current.connection_id == presence.connection_id


def drop_presence(tenant_id: str, user_id: UUID, presence: Presence) -> None:
    _cache(tenant_id).delete_if_value(
        _key("presence", user_id, presence.installation_id),
        presence.model_dump_json().encode(),
    )


def connected_installations(tenant_id: str, user_id: UUID) -> list[Presence]:
    cache = _cache(tenant_id)
    installations = _key("installations", user_id)
    present: list[Presence] = []
    for member in cache.set_members(installations, limit=MAX_INSTALLATIONS):
        presence = _presence(cache, user_id, UUID(member.decode()))
        if presence is not None:
            present.append(presence)
        else:
            cache.set_remove(installations, member)
    return present


# ---- messages to the extension ----


def _send(
    cache: CacheBackend,
    user_id: UUID,
    presence: Presence,
    message: dict[str, JsonValue],
    seconds: float = REQUEST_SECONDS,
) -> float:
    """Queue a message for the connection; returns its deadline."""
    deadline = time.time() + seconds
    key = _commands_key(user_id, presence)
    cache.rpush(key, json.dumps({**message, "deadline": deadline}))
    # No message lives past REQUEST_SECONDS, so an unread list goes with them.
    cache.expire(key, REQUEST_SECONDS)
    return deadline


def pop_message(
    tenant_id: str, user_id: UUID, presence: Presence
) -> dict[str, JsonValue] | None:
    """The next live message for this connection, waiting up to one poll.
    Messages past their deadline or of a cancelled command are dropped."""
    cache = _cache(tenant_id)
    popped = cache.blpop([_commands_key(user_id, presence)], timeout=_POLL_SECONDS)
    if popped is None:
        return None
    message = json.loads(popped[1])
    if message["deadline"] < time.time():
        return None
    command_id = message.get("command_id")
    if command_id is not None and cache.exists(_key("cancelled", command_id)):
        return None
    return message


def push_result(tenant_id: str, command_id: str, result: CommandResult) -> None:
    cache = _cache(tenant_id)
    key = _key("result", command_id)
    cache.rpush(key, result.model_dump_json())
    cache.expire(key, _RESULT_SECONDS)


# ---- grants ----


def _held_grant(
    cache: CacheBackend,
    chat_session_id: UUID,
    user_id: UUID,
    installation_id: UUID | None = None,
) -> ChromeGrant | None:
    """The chat's live grant of this user, and of this installation when given."""
    grant = _load(cache, _key("grant", chat_session_id), ChromeGrant)
    if grant is None or grant.user_id != user_id or grant.expires_at <= time.time():
        return None
    if installation_id is not None and grant.installation_id != installation_id:
        return None
    return grant


def load_grant(
    tenant_id: str, chat_session_id: UUID, user_id: UUID
) -> ChromeGrant | None:
    return _held_grant(_cache(tenant_id), chat_session_id, user_id)


def _store_grant(cache: CacheBackend, grant: ChromeGrant) -> None:
    ttl = max(1, int(grant.expires_at - time.time()))
    cache.set(_key("grant", grant.chat_session_id), grant.model_dump_json(), ex=ttl)


def bind_chat(
    tenant_id: str,
    user_id: UUID,
    chat_session_id: UUID,
    presence: Presence,
    *,
    chat_title: str,
    window_id: int | None = None,
    tab_id: int | None = None,
    side_panel: bool = False,
) -> ChromeGrant:
    """Bind the chat to the installation and tell its extension. The chat's
    grant on another installation ends; the installation's grant of another
    chat ends without a message, since the extension replaces it on the bind.
    A new bind on the same installation keeps its tabs and sites."""
    cache = _cache(tenant_id)
    installation_id = presence.installation_id
    with _grant_lock(cache, chat_session_id):
        existing = _held_grant(cache, chat_session_id, user_id)
        if existing is not None and existing.installation_id != installation_id:
            _end_grant(cache, existing, notify=True)
            existing = None
        # The installation's own lock (always taken after a chat's) keeps two
        # chats' binds from both keeping the installation.
        with cache.lock(
            _key("installation_lock", user_id, installation_id),
            timeout=_GRANT_LOCK_SECONDS,
        ):
            _drop_other_chat(cache, user_id, installation_id, chat_session_id)
            grant = ChromeGrant(
                user_id=user_id,
                installation_id=installation_id,
                chat_session_id=chat_session_id,
                chat_title=chat_title[:500],
                tabs=[],
                expires_at=time.time() + MAX_GRANT_SECONDS,
                side_panel=side_panel,
                window_id=window_id,
            )
            if existing is not None:
                grant.tabs, grant.current = existing.tabs, existing.current
                grant.once_origins = existing.once_origins
                grant.once_response_id = existing.once_response_id
            if tab_id is not None:
                grant.current = str(tab_id)
                if not any(tab.id == grant.current for tab in grant.tabs):
                    grant.tabs.append(GrantTab(id=grant.current))
            _store_grant(cache, grant)
            cache.set(
                _key("installation_grant", user_id, installation_id),
                str(chat_session_id),
                ex=MAX_GRANT_SECONDS,
            )
    _send(
        cache,
        user_id,
        presence,
        {
            "type": "bind",
            "chat_session_id": str(chat_session_id),
            "chat_title": grant.chat_title,
            "window_id": window_id,
            "tab_id": tab_id,
            "side_panel": side_panel,
            "expires_at": grant.expires_at,
        },
    )
    return grant


def _drop_other_chat(
    cache: CacheBackend, user_id: UUID, installation_id: UUID, chat_session_id: UUID
) -> None:
    """Delete this installation's grant of another chat."""
    previous = cache.get(_key("installation_grant", user_id, installation_id))
    if previous is None or previous.decode() == str(chat_session_id):
        return
    key = _key("grant", previous.decode())
    raw = cache.get(key)
    grant = _load(cache, key, ChromeGrant)
    # Compare and delete: another installation may have taken that chat.
    if (
        raw is not None
        and grant is not None
        and grant.installation_id == installation_id
    ):
        cache.delete_if_value(key, raw)


def save_grant(
    tenant_id: str, user_id: UUID, installation_id: UUID, report: GrantReport
) -> ChromeGrant | None:
    """Store the tabs that the extension reports for a grant that this
    installation holds. None when it holds none (the extension then ends
    its own)."""
    cache = _cache(tenant_id)
    with _grant_lock(cache, report.chat_session_id):
        grant = _held_grant(cache, report.chat_session_id, user_id, installation_id)
        if grant is None:
            return None
        grant.tabs, grant.current = report.tabs, report.current
        _store_grant(cache, grant)
        return grant


def end_grant(
    tenant_id: str,
    user_id: UUID,
    chat_session_id: UUID,
    *,
    notify: bool,
    installation_id: UUID | None = None,
) -> None:
    """End the chat's grant. `notify` tells the extension, for a stop from
    Onyx. A stop in the extension passes its `installation_id`, so it ends
    only a grant that it holds. A disconnected extension learns of the end
    when it reports its grant on reconnect."""
    cache = _cache(tenant_id)
    with _grant_lock(cache, chat_session_id):
        grant = _held_grant(cache, chat_session_id, user_id, installation_id)
        if grant is not None:
            _end_grant(cache, grant, notify=notify)


def _end_grant(cache: CacheBackend, grant: ChromeGrant, *, notify: bool) -> None:
    chat_session_id = grant.chat_session_id
    # The preview of an ended grant shows nothing more.
    for kind in ("grant", "frame", "pointer"):
        cache.delete(_key(kind, chat_session_id))
    cache.delete_if_value(
        _key("installation_grant", grant.user_id, grant.installation_id),
        str(chat_session_id).encode(),
    )
    presence = _presence(cache, grant.user_id, grant.installation_id)
    if notify and presence is not None:
        _send(
            cache,
            grant.user_id,
            presence,
            {"type": "end_grant", "chat_session_id": str(chat_session_id)},
        )


# ---- live preview ----


def mark_viewer(tenant_id: str, chat_session_id: UUID) -> None:
    """A web viewer watches the chat's tab; frames are kept only while one does."""
    _cache(tenant_id).set(_key("viewer", chat_session_id), "1", ex=_VIEWER_SECONDS)


def request_screencast(tenant_id: str, user_id: UUID, chat_session_id: UUID) -> None:
    """Ask the grant's extension for frames of the sites that the preview may
    show: the chat's approvals, and the "Approve once" sites while their
    response still runs."""
    grant = load_grant(tenant_id, chat_session_id, user_id)
    if grant is None:
        return
    cache = _cache(tenant_id)
    presence = _presence(cache, user_id, grant.installation_id)
    if presence is None:
        return
    origins = session_origins(tenant_id, chat_session_id)
    if grant.once_response_id is not None and response_is_running(
        cache, grant.once_response_id
    ):
        origins.update(grant.once_origins)
    _send(
        cache,
        user_id,
        presence,
        {
            "type": "screencast",
            "chat_session_id": str(chat_session_id),
            "origins": sorted(origins),
        },
        _SCREENCAST_SECONDS,
    )


def save_preview(
    tenant_id: str,
    user_id: UUID,
    installation_id: UUID,
    report: FrameReport | PointerReport,
) -> None:
    """Keep the extension's frame or pointer while a viewer watches the grant
    that this installation holds."""
    cache = _cache(tenant_id)
    chat_session_id = report.chat_session_id
    kind, ttl = (
        ("frame", _FRAME_SECONDS)
        if isinstance(report, FrameReport)
        else ("pointer", _POINTER_SECONDS)
    )
    # Under the grant's lock, so a Stop's cleanup is never undone.
    with _grant_lock(cache, chat_session_id):
        if _held_grant(
            cache, chat_session_id, user_id, installation_id
        ) is None or not cache.exists(_key("viewer", chat_session_id)):
            return
        stored = report.model_copy(update={"seq": time.time_ns()})
        cache.set(_key(kind, chat_session_id), stored.model_dump_json(), ex=ttl)


def load_frame(tenant_id: str, chat_session_id: UUID) -> FrameReport | None:
    return _load(_cache(tenant_id), _key("frame", chat_session_id), FrameReport)


def load_pointer(tenant_id: str, chat_session_id: UUID) -> PointerReport | None:
    return _load(_cache(tenant_id), _key("pointer", chat_session_id), PointerReport)


# ---- the tools' backend ----

NO_GRANT_MESSAGE = (
    "The user's Chrome is no longer connected to this chat: the user stopped "
    "it or closed the side panel."
)
SITE_ACTION_PREFIX = "onyx:chrome.site:"
NOT_CONNECTED_MESSAGE = (
    "The user's Chrome is not connected to Onyx. Ask the user to open Chrome "
    "with the Onyx extension signed in."
)
LOST_MESSAGE = (
    "The user's Chrome did not answer, so the outcome is unknown. Check the "
    "page with browser_status or browser_snapshot before you retry."
)


class ChromeBrowser(BrowserBackend):
    """The user's Chrome, through the Onyx extension. Each call checks the
    chat's grant and the installation's presence first."""

    target = BrowserTarget.CHROME

    def __init__(
        self,
        *,
        tenant_id: str,
        user_id: UUID,
        chat_session_id: UUID,
        response_id: int,
    ) -> None:
        self._tenant_id = tenant_id
        self._user_id = user_id
        self._chat_session_id = chat_session_id
        self._response_id = response_id

    def _allowed_origins(self, grant: ChromeGrant) -> set[str]:
        """The chat's approved sites, and the sites that "Approve once"
        allowed in this response."""
        allowed = session_origins(self._tenant_id, self._chat_session_id)
        if grant.once_response_id == self._response_id:
            allowed.update(grant.once_origins)
        return allowed

    def site_approval(
        self, method: str, params: dict[str, JsonValue]
    ) -> ToolApprovalDetails | None:
        grant = load_grant(self._tenant_id, self._chat_session_id, self._user_id)
        if grant is None:
            return None
        origin = _target_origin(method, params, grant)
        if origin is None or origin in self._allowed_origins(grant):
            return None
        return ToolApprovalDetails(
            display_name=f"Use {urlsplit(origin).netloc} in your Chrome",
            payload={"site": origin},
            action_id=f"{SITE_ACTION_PREFIX}{origin}",
        )

    def _record_once(self, origin: str) -> None:
        """Keep a site that this response's call used without a chat approval."""
        cache = _cache(self._tenant_id)
        with _grant_lock(cache, self._chat_session_id):
            grant = _held_grant(cache, self._chat_session_id, self._user_id)
            if grant is None:
                return
            if grant.once_response_id != self._response_id:
                grant.once_origins = []
                grant.once_response_id = self._response_id
            if origin not in grant.once_origins:
                grant.once_origins.append(origin)
            _store_grant(cache, grant)

    def call(
        self, method: str, params: dict[str, JsonValue], *, timeout_seconds: float
    ) -> dict[str, JsonValue]:
        if "screenshotPath" in params:
            raise tool_error("screenshot_path is not available in the user's Chrome.")
        if params.get("action") == "upload":
            raise tool_error("upload is not available in the user's Chrome.")
        grant = load_grant(self._tenant_id, self._chat_session_id, self._user_id)
        if grant is None:
            raise tool_error(NO_GRANT_MESSAGE)
        cache = _cache(self._tenant_id)
        presence = _presence(cache, self._user_id, grant.installation_id)
        if presence is None:
            raise tool_error(NOT_CONNECTED_MESSAGE)
        origin = _target_origin(method, params, grant)
        allowed = self._allowed_origins(grant)
        if origin is not None and origin not in allowed:
            # The call got here, so the user approved it once, or approvals
            # are off.
            self._record_once(origin)
            allowed.add(origin)
        command_id = uuid4().hex
        cancellation = current_cancellation()
        # A turn stopped during the lookups above sends nothing.
        if cancellation is not None:
            cancellation.check()
        deadline = _send(
            cache,
            self._user_id,
            presence,
            {
                "type": "command",
                "command_id": command_id,
                "chat_session_id": str(self._chat_session_id),
                "method": method,
                "params": params,
                "origins": sorted(allowed),
            },
            timeout_seconds,
        )
        while time.time() < deadline:
            if cancellation is not None and cancellation.cancelled:
                # A command still in the list must not run after the turn stopped.
                cache.set(
                    _key("cancelled", command_id),
                    "1",
                    ex=max(1, int(deadline - time.time()) + 1),
                )
                cancellation.check()
            popped = cache.blpop([_key("result", command_id)], timeout=_POLL_SECONDS)
            if popped is not None:
                reply = CommandResult.model_validate_json(popped[1])
                if reply.ok:
                    return reply.result or {}
                raise tool_error(
                    reply.error.message
                    if reply.error
                    else "The user's Chrome call failed."
                )
            # A lost or replaced connection never answers the command.
            current = _presence(cache, self._user_id, grant.installation_id)
            if current is None or current.connection_id != presence.connection_id:
                break
        raise tool_error(LOST_MESSAGE)


def session_origins(tenant_id: str, chat_session_id: UUID) -> set[str]:
    """The sites that "Approve for this chat" allowed in the chat."""
    with get_session_with_tenant(tenant_id=tenant_id) as db_session:
        actions = get_session_granted_actions(db_session, chat_session_id, None)
    return {
        action.removeprefix(SITE_ACTION_PREFIX)
        for action in actions
        if action.startswith(SITE_ACTION_PREFIX)
    }


def normalize_origin(url: str) -> str | None:
    """`scheme://host[:port]` of a URL, lowercase, without the scheme's
    default port; a bare host is https. None for other schemes and non-URLs."""
    text = url.strip()
    if "://" not in text:
        text = f"https://{text}"
    try:
        parts = urlsplit(text)
        port = parts.port
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return None
    default_port = 443 if parts.scheme == "https" else 80
    return f"{parts.scheme}://{parts.hostname}" + (
        f":{port}" if port and port != default_port else ""
    )


def _target_origin(
    method: str, params: dict[str, JsonValue], grant: ChromeGrant
) -> str | None:
    """The site that a call acts on, or None when it is not known. A status
    call reads no page."""
    if method == "status":
        return None
    url = params.get("url")
    if method in ("open", "navigate") and isinstance(url, str):
        return normalize_origin(url)
    tab = params.get("tab")
    tab_id = tab if isinstance(tab, str) else grant.current
    return next((t.origin or None for t in grant.tabs if t.id == tab_id), None)
