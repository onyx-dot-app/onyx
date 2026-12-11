"""The sites that the browser tools act on, and the sites that a chat
approved. Both browsers (`SandboxBrowser` and the user's Chrome) ask once per
site; each keeps its own approvals, with its own action prefix."""

import hashlib
import json
import re
from collections.abc import Callable
from urllib.parse import unquote, urlsplit
from uuid import UUID

import idna
from pydantic import JsonValue

from onyx.db.engine.sql_engine import get_session_with_tenant
from onyx.db.integration_policy import get_session_granted_actions

# How long a site that "Approve once" allowed stays allowed for its
# response, and how long a call remembers the site that its card showed.
ONCE_SECONDS = 8 * 3600
# The site that an approval check saw for a call that acts on no site.
NO_SITE = "-"

# The rules of the browser service's normalizeUrl (browser-service/src/paths.ts),
# so that the site a card names is the site that the browser opens.
_LOOPBACK = re.compile(
    r"^(?:localhost|127\.\d+\.\d+\.\d+|\[::1\]|0\.0\.0\.0)(?:[:/?#]|$)",
    re.IGNORECASE | re.ASCII,
)
_BARE_HOST_PORT = re.compile(r"^[^\s:/?#]+:\d+(?:[/?#]|$)", re.ASCII)
_SCHEME = re.compile(r"^[a-z][a-z\d+.-]*:", re.IGNORECASE | re.ASCII)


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
    default port. A bare host is https, or http when it is a loopback host.
    None for other schemes and non-URLs."""
    text = url.strip()
    if _BARE_HOST_PORT.match(text) or not _SCHEME.match(text):
        text = f"{'http' if _LOOPBACK.match(text) else 'https'}://{text}"
    # As a browser parses an http(s) URL: "\" is "/", and the host starts
    # after any run of slashes ("https:a.example" opens a.example).
    scheme, _, rest = text.partition(":")
    if scheme.lower() in ("http", "https"):
        text = scheme + "://" + rest.replace("\\", "/").lstrip("/")
    try:
        parts = urlsplit(text)
        port = parts.port
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return None
    # As a browser names the origin: an IPv6 host in brackets, a Unicode host
    # in its UTS46 punycode form, and no port when it is the scheme's default.
    host = unquote(parts.hostname)
    if ":" in host:
        host = f"[{host}]"
    elif not host.isascii():
        try:
            mapped = idna.uts46_remap(host, std3_rules=False, transitional=False)
            host = ".".join(
                label if label.isascii() else "xn--" + label.encode("punycode").decode()
                for label in mapped.split(".")
            )
        except (UnicodeError, idna.IDNAError):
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


def call_digest(call_id: str, method: str, params: dict[str, JsonValue]) -> str:
    """A key for the tool call `call_id`, the same for its card and its run.
    An identical call of another agent has its own key."""
    call = json.dumps([call_id, method, params], sort_keys=True)
    return hashlib.sha256(call.encode()).hexdigest()
