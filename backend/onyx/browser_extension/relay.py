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

import hashlib
import json
import time
from contextlib import nullcontext
from urllib.parse import urlsplit
from uuid import UUID, uuid4

from pydantic import BaseModel, JsonValue, ValidationError

from onyx.browser_extension.models import (
    ChromeGrant,
    CommandResult,
    GrantReport,
    GrantTab,
    Presence,
)
from onyx.cache.factory import get_cache_backend
from onyx.cache.interface import CacheBackend, CacheLock
from onyx.db.engine.sql_engine import get_session_with_tenant
from onyx.db.integration_policy import get_session_granted_builtin_actions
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
# GrantReport.tabs has the same limit
MAX_GRANT_TABS = 50
_SHOW_TAB_SECONDS = 10


def _key(*parts: object) -> str:
    return ":".join(["chrome_browser", *map(str, parts)])


def commands_key(user_id: UUID, presence: Presence) -> str:
    """The cache list of a connection's queued messages."""
    return _key("commands", user_id, presence.installation_id, presence.connection_id)


def installations_key(user_id: UUID) -> str:
    """The cache set of the user's connected installations."""
    return _key("installations", user_id)


def installation_grant_key(user_id: UUID, installation_id: UUID) -> str:
    """The cache key that names the chat which an installation serves."""
    return _key("installation_grant", user_id, installation_id)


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
    installations = installations_key(user_id)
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
    installations = installations_key(user_id)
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
    key = commands_key(user_id, presence)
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
    popped = cache.blpop([commands_key(user_id, presence)], timeout=_POLL_SECONDS)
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


def _installation_lock(
    cache: CacheBackend, user_id: UUID, installation_id: UUID
) -> CacheLock:
    """Taken after a chat's grant lock, never before it."""
    return cache.lock(
        _key("installation_lock", user_id, installation_id),
        timeout=_GRANT_LOCK_SECONDS,
    )


def _still_bound(cache: CacheBackend, grant: ChromeGrant) -> bool:
    """Whether the grant's installation still serves the grant's chat; a bind
    of another chat deletes the grant (`_drop_other_chat`)."""
    bound = cache.get(installation_grant_key(grant.user_id, grant.installation_id))
    return bound is not None and bound.decode() == str(grant.chat_session_id)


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
    keep_expiry: bool = False,
) -> ChromeGrant | None:
    """Bind the chat to the installation and tell its extension. The chat's
    grant on another installation ends; the installation's grant of another
    chat ends without a message, since the extension replaces it on the bind.
    A new bind on the same installation keeps its tabs and sites; with
    `keep_expiry` it also keeps the grant's end, so a turn that only restores
    the extension's grant does not extend the access."""
    cache = _cache(tenant_id)
    installation_id = presence.installation_id
    with _grant_lock(cache, chat_session_id):
        existing = _held_grant(cache, chat_session_id, user_id)
        if existing is not None and existing.installation_id != installation_id:
            _end_grant(cache, existing, notify=True)
            existing = None
        # A restore whose grant ended meanwhile starts no new grant.
        if keep_expiry and existing is None:
            return None
        # The installation's own lock (always taken after a chat's) keeps two
        # chats' binds from both keeping the installation.
        with _installation_lock(cache, user_id, installation_id):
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
                if keep_expiry:
                    grant.expires_at = existing.expires_at
                grant.tabs, grant.current = existing.tabs, existing.current
                grant.once_origins = existing.once_origins
                grant.once_response_id = existing.once_response_id
            if tab_id is not None:
                grant.current = str(tab_id)
                if not any(tab.id == grant.current for tab in grant.tabs):
                    # The oldest tabs leave, so the grant stays in its limit.
                    grant.tabs = grant.tabs[-(MAX_GRANT_TABS - 1) :]
                    grant.tabs.append(GrantTab(id=grant.current))
            _store_grant(cache, grant)
            cache.set(
                installation_grant_key(user_id, installation_id),
                str(chat_session_id),
                ex=MAX_GRANT_SECONDS,
            )
            # Queued under the locks, so the extension gets binds in the
            # order that the grants changed.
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
    previous = cache.get(installation_grant_key(user_id, installation_id))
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
        with _installation_lock(cache, user_id, installation_id):
            if not _still_bound(cache, grant):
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
) -> bool:
    """End the chat's grant. `notify` tells the extension, for a stop from
    Onyx. A stop in the extension passes its `installation_id`, so it ends
    only a grant that it holds. A disconnected extension learns of the end
    when it reports its grant on reconnect. Returns False only when another
    installation holds the chat's live grant; a late stop for an expired
    grant still returns True, so the caller can turn the chat's switch off."""
    cache = _cache(tenant_id)
    with _grant_lock(cache, chat_session_id):
        grant = _held_grant(cache, chat_session_id, user_id)
        if (
            grant is not None
            and installation_id is not None
            and grant.installation_id != installation_id
        ):
            return False
        # A turn that read the chat's switch before this end ends the grant
        # that it binds after it (`revoked_since`).
        cache.set(
            _key("revoked", user_id, chat_session_id),
            repr(time.time()),
            ex=MAX_GRANT_SECONDS,
        )
        if grant is not None:
            _end_grant(cache, grant, notify=notify)
        return True


def revoked_since(
    tenant_id: str, user_id: UUID, chat_session_id: UUID, since: float
) -> bool:
    """Whether the user's access of the chat ended (a stop, or the switch
    turned off) at or after `since`, a `time.time()` value. Keyed by user, so
    another user's message cannot end it."""
    value = _cache(tenant_id).get(_key("revoked", user_id, chat_session_id))
    if value is None:
        return False
    text = value.decode() if isinstance(value, bytes) else str(value)
    return float(text) >= since


def _end_grant(cache: CacheBackend, grant: ChromeGrant, *, notify: bool) -> None:
    chat_session_id = grant.chat_session_id
    cache.delete(_key("grant", chat_session_id))
    cache.delete_if_value(
        installation_grant_key(grant.user_id, grant.installation_id),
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


# ---- show the chat's tab ----


def show_tab(tenant_id: str, user_id: UUID, chat_session_id: UUID) -> bool:
    """Ask the grant's extension to bring the chat's current tab to the front.
    False when the chat has no tab in a connected Chrome."""
    grant = load_grant(tenant_id, chat_session_id, user_id)
    if grant is None or grant.current is None:
        return False
    cache = _cache(tenant_id)
    presence = _presence(cache, user_id, grant.installation_id)
    if presence is None:
        return False
    _send(
        cache,
        user_id,
        presence,
        {"type": "show_tab", "chat_session_id": str(chat_session_id)},
        _SHOW_TAB_SECONDS,
    )
    return True


# ---- the tools' backend ----

NO_GRANT_MESSAGE = (
    "The user's Chrome is no longer connected to this chat: the user stopped "
    "it or closed the side panel. Do not retry the browser in this response. "
    "Tell the user that Chrome access ended."
)
SITE_ACTION_PREFIX = "onyx:chrome.site:"
NOT_CONNECTED_MESSAGE = (
    "The user's Chrome is not connected to Onyx: the Onyx extension is not "
    'installed, is turned off, or is not signed in to Onyx. "Your Chrome" is '
    "on for this chat. Do not retry the browser in this response. Tell the user "
    "to turn on the Onyx extension in Chrome and sign in to Onyx there, then "
    "send the message again. If the user wants the sandbox browser, call "
    "browser_switch when available. Otherwise the user can "
    'turn off "Your Chrome" in the chat\'s Actions menu.'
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
        # The call checks that it still acts on the site that the user saw.
        _cache(self._tenant_id).set(
            self._asked_key(method, params), origin, ex=MAX_GRANT_SECONDS
        )
        return ToolApprovalDetails(
            display_name=f"Use {urlsplit(origin).netloc} in your Chrome",
            payload={"site": origin},
            builtin_action=f"{SITE_ACTION_PREFIX}{origin}",
        )

    def _asked_key(self, method: str, params: dict[str, JsonValue]) -> str:
        call = json.dumps([method, params], sort_keys=True)
        digest = hashlib.sha256(call.encode()).hexdigest()
        return _key("asked", self._chat_session_id, self._response_id, digest)

    def _record_once(self, origin: str) -> None:
        """Keep a site that this response's call used without a chat approval."""
        cache = _cache(self._tenant_id)
        with _grant_lock(cache, self._chat_session_id):
            grant = _held_grant(cache, self._chat_session_id, self._user_id)
            if grant is None:
                return
            with _installation_lock(cache, self._user_id, grant.installation_id):
                if not _still_bound(cache, grant):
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
            connected = connected_installations(self._tenant_id, self._user_id)
            raise tool_error(NO_GRANT_MESSAGE if connected else NOT_CONNECTED_MESSAGE)
        cache = _cache(self._tenant_id)
        presence = _presence(cache, self._user_id, grant.installation_id)
        if presence is None:
            raise tool_error(NOT_CONNECTED_MESSAGE)
        origin = _target_origin(method, params, grant)
        allowed = self._allowed_origins(grant)
        if origin is not None and origin not in allowed:
            # The call got here, so the user approved it once, or approvals
            # are off. A tab that moved to another site during the approval
            # asks again.
            asked = cache.get(self._asked_key(method, params))
            if asked is not None and asked.decode() != origin:
                raise tool_error(
                    f"The tab moved to {urlsplit(origin).netloc} while the "
                    "user's approval waited. Call again, so Onyx asks the user "
                    "about that site."
                )
            self._record_once(origin)
            allowed.add(origin)
        command_id = uuid4().hex
        cancellation = current_cancellation()
        # A turn stopped during the lookups above sends nothing.
        if cancellation is not None:
            cancellation.check()

        def mark_cancelled() -> None:
            # A command still in the list must not run after the turn stopped.
            cache.set(_key("cancelled", command_id), "1", ex=int(timeout_seconds) + 1)

        with (
            cancellation.on_cancel(mark_cancelled)
            if cancellation is not None
            else nullcontext()
        ):
            return self._run(
                cache,
                presence,
                grant,
                command_id,
                method,
                params,
                allowed,
                timeout_seconds,
            )

    def _run(
        self,
        cache: CacheBackend,
        presence: Presence,
        grant: ChromeGrant,
        command_id: str,
        method: str,
        params: dict[str, JsonValue],
        allowed: set[str],
        timeout_seconds: float,
    ) -> dict[str, JsonValue]:
        cancellation = current_cancellation()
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
            if cancellation is not None:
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
        actions = get_session_granted_builtin_actions(db_session, chat_session_id)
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
    # As a browser names the origin: an IPv6 host in brackets, a Unicode host
    # in its ASCII (punycode) form, and no port when it is the scheme's default.
    host = parts.hostname
    if ":" in host:
        host = f"[{host}]"
    elif not host.isascii():
        try:
            host = host.encode("idna").decode("ascii")
        except UnicodeError:
            return None
    default_port = 443 if parts.scheme == "https" else 80
    return f"{parts.scheme}://{host}" + (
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
    # Back and Forward leave the current page: the driver checks the page
    # that they reach, so the one that they leave needs no approval.
    if method == "navigate" and params.get("history") in ("back", "forward"):
        return None
    tab = params.get("tab")
    tab_id = tab if isinstance(tab, str) else grant.current
    return next((t.origin or None for t in grant.tabs if t.id == tab_id), None)
