"""The sites that the browser tools act on, and the sites that a chat
approved. Both browsers (`SandboxBrowser` and the user's Chrome) ask once per
site; each keeps its own approvals, with its own action prefix."""

import hashlib
import json
from collections.abc import Callable
from urllib.parse import urlsplit
from uuid import UUID

from pydantic import JsonValue

from onyx.db.engine.sql_engine import get_session_with_tenant
from onyx.db.integration_policy import get_session_granted_actions

# How long a site that "Approve once" allowed stays allowed for its
# response, and how long a call remembers the site that its card showed.
ONCE_SECONDS = 8 * 3600
# The site that an approval check saw for a call that acts on no site.
NO_SITE = "-"


def session_origins(tenant_id: str, chat_session_id: UUID, prefix: str) -> set[str]:
    """The sites that "Approve for this chat" allowed in the chat, for the
    actions that start with `prefix`."""
    with get_session_with_tenant(tenant_id=tenant_id) as db_session:
        actions = get_session_granted_actions(db_session, chat_session_id, None)
    return {
        action.removeprefix(prefix) for action in actions if action.startswith(prefix)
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


def target_origin(
    method: str,
    params: dict[str, JsonValue],
    tab_origin: Callable[[str | None], str | None],
) -> str | None:
    """The site that a call acts on, or None when it is not known.
    `tab_origin` gives the site of a tab (None: the current tab). A status
    call reads no page."""
    if method == "status":
        return None
    url = params.get("url")
    if method in ("open", "navigate") and isinstance(url, str):
        return normalize_origin(url)
    # Back and Forward leave the current page: the browser checks the page
    # that they reach, so the one that they leave needs no approval.
    if method == "navigate" and params.get("history") in ("back", "forward"):
        return None
    if method == "open" and params.get("newTab") is True:
        return None
    tab = params.get("tab")
    return tab_origin(tab if isinstance(tab, str) else None)


def call_digest(method: str, params: dict[str, JsonValue]) -> str:
    """A key for one call, the same for the card and for the run."""
    call = json.dumps([method, params], sort_keys=True)
    return hashlib.sha256(call.encode()).hexdigest()
