"""Paces the calls of a Microsoft connector to Graph and SharePoint REST.

Microsoft counts resource units (RU) for each app registration in a tenant.
Each call type has a cost. The pacer takes the cost of a call from the shared
source-API limiter before the call goes out. When Microsoft answers 429 or
503, the pacer reports the refusal, and reports the Retry-After time so that
every thread of every worker on the app waits.

The pacer also names the client. Microsoft gives priority to traffic with a
User-Agent of the form ``ISV|<company>|<app>/<version>``.

A connector with no limiter has no pacer. Its calls go out as before, with
the User-Agent.
"""

import re
import weakref
from collections.abc import Callable
from enum import Enum
from functools import partial
from typing import Any

import requests
from office365.runtime.client_object import ClientObject
from office365.runtime.client_request import ClientRequest
from office365.runtime.client_runtime_context import ClientRuntimeContext
from office365.runtime.http.http_method import HttpMethod
from office365.runtime.http.request_options import RequestOptions
from office365.runtime.queries.client_query import ClientQuery

from onyx import __version__
from onyx.configs.app_configs import REQUEST_TIMEOUT_SECONDS
from onyx.connectors.cross_connector_utils.server_wait import bound_server_wait
from onyx.connectors.interfaces import SourceApiLimiter
from onyx.utils.retry_after import parse_retry_after_seconds

# The one budget of an app registration. Graph and SharePoint REST calls
# count toward the same limit.
GRAPH_LIMITER_API = "graph"
# The fetches of pre-authenticated download links. The link host is not
# Graph: a fetch costs no RU, and the host throttles on its own. So these
# fetches have a lane of their own, with its own learned rate and pause.
DOWNLOAD_LIMITER_API = "download"

USER_AGENT_HEADER = "User-Agent"
MICROSOFT_USER_AGENT = f"ISV|Onyx|Onyx/{__version__}"

THROTTLE_STATUSES: frozenset[int] = frozenset({429, 503})
_RATE_LIMIT_STATUS = 429
_SERVER_WAIT_SOURCE = "microsoft_graph"


class MicrosoftCall(str, Enum):
    """The call types that Microsoft gives a cost in resource units."""

    ITEM_GET = "item_get"
    DELTA_PAGE = "delta_page"
    CHILDREN_PAGE = "children_page"
    DOWNLOAD = "download"
    LINK_DOWNLOAD = "link_download"
    PERMISSION = "permission"
    REST = "rest"
    OTHER = "other"


RU_COSTS: dict[MicrosoftCall, int] = {
    MicrosoftCall.ITEM_GET: 1,
    MicrosoftCall.DELTA_PAGE: 1,
    MicrosoftCall.CHILDREN_PAGE: 2,
    MicrosoftCall.DOWNLOAD: 1,
    MicrosoftCall.LINK_DOWNLOAD: 0,
    MicrosoftCall.PERMISSION: 5,
    MicrosoftCall.REST: 5,
    MicrosoftCall.OTHER: 1,
}


_DRIVE_ITEM_PATH = re.compile(r"/drives/[^/]+/(items/[^/]+|root(:/.+)?)$")
_SITE_PAGE_PATH = re.compile(
    r"/sites/[^/]+/pages/(?!microsoft\.graph\.)[^/]+(/microsoft\.graph\.sitepage)?$"
)


def graph_call_type(url: str) -> MicrosoftCall:
    """The call type of a Graph request, from its URL. One table for the raw
    requests and the requests that the office365 SDK builds, so a new call
    site cannot go out with no cost."""
    path = url.split("?", 1)[0].rstrip("/").lower()
    if path.endswith("/permissions") or "/permissions/" in path:
        return MicrosoftCall.PERMISSION
    if path.endswith("/children"):
        return MicrosoftCall.CHILDREN_PAGE
    if path.endswith("/delta"):
        return MicrosoftCall.DELTA_PAGE
    if path.endswith(("/content", "/$value")):
        return MicrosoftCall.DOWNLOAD
    if _DRIVE_ITEM_PATH.search(path) or _SITE_PAGE_PATH.search(path):
        return MicrosoftCall.ITEM_GET
    return MicrosoftCall.OTHER


class MicrosoftRequestPacer:
    """Takes the cost of each call from the limiter, and reports refusals."""

    def __init__(self, limiter: SourceApiLimiter) -> None:
        self._limiter = limiter

    def acquire(self, call: MicrosoftCall) -> None:
        """Waits until the call fits its lane's budget and no pause of the
        lane is on. Call it before each try of a request. A link download
        takes one fetch from the download lane and no Graph RU."""
        if call is MicrosoftCall.LINK_DOWNLOAD:
            self._limiter.acquire(DOWNLOAD_LIMITER_API, 1)
            return
        self._limiter.acquire(GRAPH_LIMITER_API, RU_COSTS[call])

    def report_response(
        self,
        status: int | None,
        retry_after: str | None,
        call: MicrosoftCall | None = None,
    ) -> None:
        """Reports a 429 or 503 answer to the lane of ``call``: the download
        lane for a link download, else the Graph lane. Call it from the
        thread that sent the request, before the retry wait."""
        if status not in THROTTLE_STATUSES:
            return
        api = (
            DOWNLOAD_LIMITER_API
            if call is MicrosoftCall.LINK_DOWNLOAD
            else GRAPH_LIMITER_API
        )
        seconds = parse_retry_after_seconds(retry_after)
        if seconds is not None and seconds > 0:
            self._limiter.report_retry_after(
                api,
                bound_server_wait(seconds, _SERVER_WAIT_SOURCE, classify=False),
            )
        if status == _RATE_LIMIT_STATUS:
            self._limiter.report_rate_limit(api, None, user_scope=False)


PacerSource = Callable[[], MicrosoftRequestPacer | None]
# The pacer source of each client, so that a retry loop can report a refusal
# from the client. A source lives only as long as its client.
_PACER_SOURCES: weakref.WeakKeyDictionary[ClientRuntimeContext, PacerSource] = (
    weakref.WeakKeyDictionary()
)


def _send_paced(
    sender: ClientRequest,
    get_pacer: PacerSource,
    call: MicrosoftCall | None,
    request: RequestOptions,
) -> requests.Response:
    """``ClientRequest.execute_request_direct`` of office365 2.6.2, with the
    pacer and a timeout. The SDK sends with no timeout, so a connection that
    stops answering holds the calling thread until its process exits."""
    sender.beforeExecute.notify(request)
    pacer = get_pacer()
    if pacer is not None:
        # A hook of the query can set the URL, as the SDK does for the next
        # page of a listing. So read the URL only after all hooks.
        pacer.acquire(call or graph_call_type(request.url))
    common: dict[str, Any] = {
        "url": request.url,
        "headers": request.headers,
        "auth": request.auth,
        "verify": request.verify,
        "proxies": request.proxies,
    }
    timeout = REQUEST_TIMEOUT_SECONDS
    if request.method == HttpMethod.Post:
        if request.is_bytes or request.is_file:
            response = requests.post(**common, timeout=timeout, data=request.data)
        else:
            response = requests.post(**common, timeout=timeout, json=request.data)
    elif request.method == HttpMethod.Patch:
        response = requests.patch(**common, timeout=timeout, json=request.data)
    elif request.method == HttpMethod.Delete:
        response = requests.delete(**common, timeout=timeout)
    elif request.method == HttpMethod.Put:
        response = requests.put(**common, timeout=timeout, data=request.data)
    else:
        response = requests.get(**common, timeout=timeout, stream=request.stream)
    response.raise_for_status()
    return response


def prepare_sdk_client[C: ClientRuntimeContext](
    client: C,
    get_pacer: PacerSource,
    call: MicrosoftCall | None = None,
) -> C:
    """Makes every request of an office365 SDK client carry the User-Agent,
    time out after REQUEST_TIMEOUT_SECONDS and, with a pacer, take its cost
    first. ``get_pacer`` is read for each request, because a connector gets
    its limiter after its credentials. ``call`` is the type of every request
    of the client. None reads the type from each request URL."""

    def before_request(request: RequestOptions) -> None:
        request.headers[USER_AGENT_HEADER] = MICROSOFT_USER_AGENT

    client.before_execute(before_request, once=False)
    sender = client.pending_request()
    sender.execute_request_direct = partial(_send_paced, sender, get_pacer, call)
    _PACER_SOURCES[client] = get_pacer
    return client


def sdk_client_pacer(client: ClientRuntimeContext) -> MicrosoftRequestPacer | None:
    """The pacer of a client from ``prepare_sdk_client``, if it has one."""
    get_pacer = _PACER_SOURCES.get(client)
    return get_pacer() if get_pacer is not None else None


def sdk_query_pacer(query: ClientQuery | ClientObject) -> MicrosoftRequestPacer | None:
    """The pacer of the client that an SDK query runs on, if the client is
    from ``prepare_sdk_client`` and has one."""
    context = query.context
    if not isinstance(context, ClientRuntimeContext):
        return None
    return sdk_client_pacer(context)
