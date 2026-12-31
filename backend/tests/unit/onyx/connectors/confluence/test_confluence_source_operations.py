import json
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from typing import Any
from unittest import mock
from urllib.parse import parse_qs, urlparse

import pytest
import requests
from atlassian.errors import ApiError
from urllib3.exceptions import ProtocolError

from onyx.connectors import outbound_http
from onyx.connectors.confluence import source_operations
from onyx.connectors.confluence import utils as confluence_utils
from onyx.connectors.confluence.connector import ConfluenceConnector
from onyx.connectors.confluence.source_operations import (
    ConfluenceProbeVariant,
    ConfluenceRestSpacePermissionsNotAvailableError,
    ConfluenceRetriesExhaustedError,
    ConfluenceSourceOperations,
    ConfluenceSpaceNotFoundError,
    ConfluenceSpacePermissionsVariant,
    ConfluenceUserEmailVariant,
    ConfluenceUserListVariant,
    _OnyxConfluence,
)
from onyx.connectors.exceptions import (
    ConnectorValidationError,
    InsufficientPermissionsError,
)
from onyx.connectors.interfaces import CredentialsProviderInterface
from onyx.server.security.models import SSRFProtectionLevel
from tests.unit.onyx.connectors.confluence.confluence_gateway_fakes import (
    gateway_with_client,
)

_WIKI_BASE = "https://confluence.example.com"
_ATTACHMENT: dict[str, Any] = {
    "id": "att1",
    "title": "spec.pdf",
    "_links": {"download": "/download/attachments/1/spec.pdf"},
}


def _provider() -> mock.Mock:
    provider = mock.Mock(spec=CredentialsProviderInterface)
    provider.is_dynamic.return_value = False
    provider.get_credentials.return_value = {
        "confluence_username": "user",
        "confluence_access_token": "token",
    }
    provider.get_provider_key.return_value = "key"
    provider.__enter__ = mock.Mock(return_value=None)
    provider.__exit__ = mock.Mock(return_value=None)
    return provider


def _response(status_code: int, content: bytes = b"") -> requests.Response:
    response = requests.Response()
    response.status_code = status_code
    response._content = content
    response.url = _WIKI_BASE
    return response


def _sdk_client(*responses: requests.Response) -> mock.Mock:
    sdk = mock.Mock()
    sdk.url = _WIKI_BASE
    sdk.session.get.side_effect = list(responses)
    return sdk


def _transport(sdk: mock.Mock, is_cloud: bool = False) -> _OnyxConfluence:
    client = _OnyxConfluence(
        is_cloud=is_cloud, url=_WIKI_BASE, credentials_provider=_provider()
    )
    client._confluence = sdk
    client._kwargs = client.shared_base_kwargs
    return client


@pytest.fixture
def fake_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    """Makes retry waits instant: sleep advances a fake monotonic clock."""
    now = 0.0

    def monotonic() -> float:
        return now

    def sleep(seconds: float) -> None:
        nonlocal now
        now += seconds

    fake_time = SimpleNamespace(monotonic=monotonic, sleep=sleep)
    monkeypatch.setattr(source_operations, "time", fake_time)
    monkeypatch.setattr(confluence_utils, "time", fake_time)


@pytest.mark.usefixtures("fake_clock")
def test_download_attachment_retries_server_errors() -> None:
    sdk = _sdk_client(_response(503), _response(200, b"file bytes"))
    gateway = gateway_with_client(_transport(sdk), wiki_base=_WIKI_BASE)

    content = gateway.download_attachment(attachment=_ATTACHMENT, parent_content_id="1")

    assert content == b"file bytes"
    assert sdk.session.get.call_count == 2
    sdk.session.get.assert_called_with(_WIKI_BASE + "/download/attachments/1/spec.pdf")


def test_download_attachment_uses_the_refreshed_client() -> None:
    stale_sdk = _sdk_client(_response(200, b"stale"))
    fresh_sdk = _sdk_client(_response(200, b"fresh"))
    client = _transport(stale_sdk)
    client.static_credentials = None
    client._client_token = "stale"
    gateway = gateway_with_client(client, wiki_base=_WIKI_BASE)

    with (
        mock.patch.object(
            client,
            "_current_credentials",
            return_value={"confluence_access_token": "fresh"},
        ),
        mock.patch.object(
            client, "_initialize_connection_helper", return_value=fresh_sdk
        ) as rebuild,
    ):
        content = gateway.download_attachment(
            attachment=_ATTACHMENT, parent_content_id="1"
        )

    assert content == b"fresh"
    rebuild.assert_called_once()
    stale_sdk.session.get.assert_not_called()


def test_download_attachment_raises_on_client_error() -> None:
    sdk = _sdk_client(_response(404))
    gateway = gateway_with_client(_transport(sdk), wiki_base=_WIKI_BASE)

    with pytest.raises(requests.HTTPError):
        gateway.download_attachment(attachment=_ATTACHMENT, parent_content_id="1")
    assert sdk.session.get.call_count == 1


def test_download_attachment_does_not_retry_a_403() -> None:
    sdk = _sdk_client(_response(403), _response(200, b"file bytes"))
    gateway = gateway_with_client(_transport(sdk), wiki_base=_WIKI_BASE)

    with pytest.raises(requests.HTTPError) as raised:
        gateway.download_attachment(attachment=_ATTACHMENT, parent_content_id="1")
    assert raised.value.response is not None
    assert raised.value.response.status_code == 403
    assert sdk.session.get.call_count == 1


@pytest.mark.usefixtures("fake_clock")
def test_exhausted_retries_raise_with_the_last_status() -> None:
    client = _transport(_sdk_client())

    def always_rate_limited(_confluence: Any) -> bytes:
        response = _response(429)
        raise requests.HTTPError(response=response)

    with pytest.raises(ConfluenceRetriesExhaustedError) as raised:
        client._call_with_retries(always_rate_limited)
    assert raised.value.last_status_code == 429


@pytest.mark.usefixtures("fake_clock")
def test_page_listing_waits_out_a_rate_limit_without_retry_after() -> None:
    """The SDK returns such a 429 as a normal response. Without a wait the
    listing swaps the body format, asks again at once and ends the run."""
    page = _response(200, json.dumps({"results": [{"id": "1"}], "_links": {}}).encode())
    sdk = _sdk_client()
    sdk.get.side_effect = [_response(429), _response(429), page]
    client = _transport(sdk)

    results = list(client.paginated_cql_retrieval("type=page", "body.storage.value"))

    assert results == [{"id": "1"}]
    paths = [call.kwargs["path"] for call in sdk.get.call_args_list]
    assert len(paths) == 3
    assert len(set(paths)) == 1
    assert "body.storage.value" in paths[0]
    # 5 s after the first answer, 10 s after the second.
    assert source_operations.time.monotonic() >= 15


@pytest.mark.usefixtures("fake_clock")
def test_page_listing_that_stays_rate_limited_raises_the_429() -> None:
    """The capability checks read the status from the ``HTTPError``."""
    sdk = _sdk_client()
    sdk.get.return_value = _response(429)
    client = _transport(sdk)

    with pytest.raises(requests.HTTPError) as raised:
        list(client.paginated_cql_retrieval("type=page", "body.storage.value"))

    assert raised.value.response is not None
    assert raised.value.response.status_code == 429
    assert sdk.get.call_count == 5


@pytest.mark.usefixtures("fake_clock")
def test_one_by_one_listing_does_not_skip_a_rate_limited_item() -> None:
    end_of_list = _response(200, b'{"results": [], "_links": {}}')
    item_answers = iter([_response(429)] * 5)
    sdk = _sdk_client()

    def get(path: str, **_: Any) -> requests.Response:
        is_single_item = "limit=1&" in path
        return next(item_answers, end_of_list) if is_single_item else _response(500)

    sdk.get.side_effect = get
    client = _transport(sdk)

    with pytest.raises(requests.HTTPError) as raised:
        list(client.paginated_cql_retrieval("type=page", limit=5))

    assert raised.value.response is not None
    assert raised.value.response.status_code == 429


@pytest.mark.usefixtures("fake_clock")
@pytest.mark.parametrize(
    "error",
    [
        TimeoutError,
        requests.ConnectTimeout,
        requests.ConnectionError,
        requests.exceptions.ChunkedEncodingError,
    ],
)
def test_one_by_one_listing_does_not_skip_an_item_for_a_server_failure(
    error: type[Exception],
) -> None:
    """A prune deletes the documents that a listing lacks."""
    sdk = _sdk_client()
    items = [b'{"results": [{"id": "1"}]}', b'{"results": [{"id": "3"}]}']
    answers = iter([_response(200, item) for item in items])

    def get(path: str, **_: Any) -> requests.Response:
        if "limit=1&" not in path:
            return _response(500)
        if "start=1" in path:
            if error is not TimeoutError:
                raise error("no answer")
            # The call outlives the time budget, so the retry raises.
            source_operations.time.sleep(601)
            return _response(429)
        return next(answers, _response(200, b'{"results": []}'))

    sdk.get.side_effect = get
    client = _transport(sdk)

    with pytest.raises(error):
        list(client.paginated_cql_retrieval("type=page", limit=5))


class _HangingSite(ThreadingHTTPServer):
    """Fails on a page of items. Of the single items 0 to 3, item 1 gets no
    answer, or headers and then no body."""

    daemon_threads = True

    def __init__(self, *, send_headers: bool) -> None:
        super().__init__(("127.0.0.1", 0), _HangingSiteHandler)
        self.send_headers = send_headers
        self.stopped = threading.Event()
        self.item_requests: list[int] = []


class _HangingSiteHandler(BaseHTTPRequestHandler):
    server: _HangingSite

    def do_GET(self) -> None:  # noqa: N802
        query = parse_qs(urlparse(self.path).query)
        if query["limit"] != ["1"]:
            self._answer(500, b"{}")
            return
        item = int(query["start"][0])
        self.server.item_requests.append(item)
        if item == 1:
            if self.server.send_headers:
                self.send_response(200)
                self.send_header("Content-Length", "100")
                self.end_headers()
            self.server.stopped.wait()
            return
        results = [{"id": str(item)}] if item < 4 else []
        self._answer(200, json.dumps({"results": results}).encode())

    def _answer(self, status: int, body: bytes) -> None:
        self.send_response(status)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002, ARG002
        return


@pytest.fixture(params=[False, True], ids=["no-answer", "headers-only"])
def hanging_site(request: pytest.FixtureRequest) -> Iterator[_HangingSite]:
    server = _HangingSite(send_headers=request.param)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.stopped.set()
    server.shutdown()
    server.server_close()


def test_one_by_one_listing_skips_the_item_that_times_out(
    hanging_site: _HangingSite, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The real SDK and session, so the timeout arrives as in production."""
    monkeypatch.setenv("NO_PROXY", "*")
    monkeypatch.setattr(
        outbound_http,
        "get_security_settings",
        lambda: SimpleNamespace(ssrf_protection_level=SSRFProtectionLevel.VALIDATE_LLM),
    )
    client = _OnyxConfluence(
        is_cloud=False,
        url=f"http://127.0.0.1:{hanging_site.server_address[1]}",
        credentials_provider=_provider(),
        timeout=1,
    )
    client._initialize_connection(**source_operations._FINAL_KWARGS)

    results = list(client.paginated_cql_retrieval("type=page", limit=5))

    assert [result["id"] for result in results] == ["0", "2", "3"]
    # One request for the item: a read timeout is not retried.
    assert hanging_site.item_requests == [0, 1, 2, 3, 4]


def test_one_by_one_listing_raises_when_no_item_gets_an_answer() -> None:
    sdk = _sdk_client()

    def get(path: str, **_: Any) -> requests.Response:
        if "limit=1&" in path:
            raise requests.ReadTimeout("Read timed out.")
        return _response(500)

    sdk.get.side_effect = get
    client = _transport(sdk)

    with pytest.raises(requests.ReadTimeout):
        list(client.paginated_cql_retrieval("type=page", limit=5))
    # The page of 5 items, then each item one time.
    assert sdk.get.call_count == 6


def test_download_attachment_cloud_needs_parent_id() -> None:
    gateway = gateway_with_client(
        _transport(_sdk_client(), is_cloud=True), is_cloud=True
    )

    with pytest.raises(ValueError):
        gateway.download_attachment(attachment=_ATTACHMENT, parent_content_id=None)


@pytest.mark.parametrize("scoped_token", [False, True])
def test_connector_probes_the_site_once(scoped_token: bool) -> None:
    """One probe and one tenant_info lookup per connector, even though
    validation builds a second, low-timeout client."""
    connector = ConfluenceConnector(
        wiki_base=_WIKI_BASE, is_cloud=True, space="KEY", scoped_token=scoped_token
    )

    with (
        mock.patch.object(_OnyxConfluence, "_probe_connection") as probe,
        mock.patch.object(
            source_operations,
            "scoped_url",
            return_value="https://api.atlassian.com/ex/confluence/cloud-id",
        ) as resolve_scoped_url,
        mock.patch.object(
            ConfluenceSourceOperations,
            "list_spaces",
            return_value=iter([{"key": "KEY"}]),
        ),
        mock.patch.object(
            _OnyxConfluence, "get_cloud_space", return_value={"key": "KEY"}
        ),
    ):
        connector.set_credentials_provider(_provider())
        connector.validate_connector_settings()

        probe.assert_called_once()
        assert resolve_scoped_url.call_count == (1 if scoped_token else 0)
        gateway = connector.source_operations
        assert gateway._cached_client is not None
        assert gateway._cached_fast_client is not None
        assert gateway._cached_client is not gateway._cached_fast_client


def test_probe_site_rejects_a_mismatched_variant() -> None:
    gateway = ConfluenceSourceOperations(
        credentials_provider=_provider(),
        connector_specific_config={"wiki_base": _WIKI_BASE, "is_cloud": False},
    )

    with pytest.raises(ValueError):
        gateway.probe_site(variant=ConfluenceProbeVariant.SCOPED)


def test_probe_site_leaves_the_client_in_use_alone() -> None:
    """The probe swaps its client's connection settings, so it runs on a new
    client while other threads keep calling the cached one."""
    gateway = gateway_with_client(mock.Mock())
    in_use: Any = gateway._cached_client
    probing = mock.Mock()
    probe_started = threading.Barrier(2, timeout=10)
    other_thread_done = threading.Barrier(2, timeout=10)

    def probe(**_: Any) -> None:
        probe_started.wait()
        other_thread_done.wait()

    probing._probe_connection.side_effect = probe
    clients_seen: list[Any] = []

    def call_during_probe() -> None:
        probe_started.wait()
        clients_seen.append(gateway._client())
        other_thread_done.wait()

    other = threading.Thread(target=call_during_probe)
    other.start()
    with mock.patch.object(gateway, "_build_client", return_value=probing):
        gateway.probe_site(variant=ConfluenceProbeVariant.UNSCOPED)
    other.join()

    assert clients_seen == [in_use]
    in_use._probe_connection.assert_not_called()
    assert gateway._cached_client is probing


def test_get_space_translates_the_sdk_error() -> None:
    client = mock.Mock(spec=_OnyxConfluence)
    client.get_space = mock.Mock(side_effect=ApiError("no such space"))
    gateway = gateway_with_client(client)
    connector = ConfluenceConnector(wiki_base=_WIKI_BASE, is_cloud=False, space="X")
    connector._source_operations = gateway

    with pytest.raises(ConfluenceSpaceNotFoundError):
        gateway.get_space(space_key="X")
    client.retrieve_confluence_spaces.return_value = iter([{"key": "Y"}])
    with pytest.raises(ConnectorValidationError, match="Invalid Confluence space key"):
        connector.validate_connector_settings()


def _json_response(status_code: int, payload: Any) -> requests.Response:
    return _response(status_code, json.dumps(payload).encode())


def _dc_gateway(sdk: mock.Mock) -> ConfluenceSourceOperations:
    return gateway_with_client(_transport(sdk), wiki_base=_WIKI_BASE)


def test_dc_rest_space_permissions_404_signals_fallback() -> None:
    sdk = mock.Mock()
    sdk.get.return_value = _json_response(404, {})

    with pytest.raises(ConfluenceRestSpacePermissionsNotAvailableError):
        _dc_gateway(sdk).get_space_permissions(
            variant=ConfluenceSpacePermissionsVariant.DC_REST, space_key="ENG"
        )


def test_dc_rest_space_permissions_500_means_not_admin() -> None:
    sdk = mock.Mock()
    sdk.get.return_value = _json_response(500, {})

    with pytest.raises(InsufficientPermissionsError, match="CONFSERVER-99908"):
        _dc_gateway(sdk).get_space_permissions(
            variant=ConfluenceSpacePermissionsVariant.DC_REST, space_key="ENG"
        )


def test_dc_jsonrpc_space_permissions_websudo_html() -> None:
    sdk = mock.Mock()
    html = _response(200, b"<html>WebSudoRequiredException</html>")
    html.headers["Content-Type"] = "text/html"
    sdk.post.return_value = html

    with pytest.raises(ConnectorValidationError, match="WebSudo"):
        _dc_gateway(sdk).get_space_permissions(
            variant=ConfluenceSpacePermissionsVariant.DC_JSONRPC, space_key="ENG"
        )


def test_dc_jsonrpc_space_permissions_returns_result() -> None:
    permission_sets = [{"type": "VIEWSPACE", "spacePermissions": []}]
    sdk = mock.Mock()
    sdk.post.return_value = _json_response(200, {"result": permission_sets})

    assert (
        _dc_gateway(sdk).get_space_permissions(
            variant=ConfluenceSpacePermissionsVariant.DC_JSONRPC, space_key="ENG"
        )
        == permission_sets
    )


@pytest.mark.parametrize("status_code", [403, 404])
def test_content_read_restrictions_unreadable_is_none(status_code: int) -> None:
    sdk = mock.Mock()
    sdk.get.return_value = _response(status_code, b"draft")

    assert _dc_gateway(sdk).get_content_read_restrictions(content_id="1") is None


def test_list_users_rejects_a_mismatched_variant() -> None:
    gateway = gateway_with_client(mock.Mock(spec=_OnyxConfluence), is_cloud=False)

    with pytest.raises(ValueError):
        gateway.list_users(variant=ConfluenceUserListVariant.CLOUD)


@pytest.mark.parametrize(
    ("variant", "is_cloud"),
    [
        (ConfluenceSpacePermissionsVariant.CLOUD, False),
        (ConfluenceSpacePermissionsVariant.DC_REST, True),
        (ConfluenceSpacePermissionsVariant.DC_JSONRPC, True),
    ],
)
def test_get_space_permissions_rejects_a_mismatched_variant(
    variant: ConfluenceSpacePermissionsVariant, is_cloud: bool
) -> None:
    client = mock.Mock()
    gateway = gateway_with_client(client, is_cloud=is_cloud)

    with pytest.raises(ValueError):
        gateway.get_space_permissions(variant=variant, space_key="ENG")
    client.get_space.assert_not_called()


def test_username_email_lookup_swallows_errors() -> None:
    source_operations._USERNAME_TO_EMAIL_CACHE.clear()
    client = mock.Mock(spec=_OnyxConfluence)
    client._url = _WIKI_BASE
    client.get_mobile_parameters = mock.Mock(
        side_effect=requests.HTTPError(response=_response(403))
    )

    email = gateway_with_client(client).get_user_email(
        variant=ConfluenceUserEmailVariant.USERNAME, user="alice"
    )

    assert email is None


def test_uncached_userkey_email_lookup_skips_the_cache() -> None:
    """The cache keeps a None result for a userKey; a check reads past it."""
    source_operations._USER_KEY_TO_EMAIL_CACHE.clear()
    client = mock.Mock(spec=_OnyxConfluence)
    client._url = _WIKI_BASE
    client.get_user_details_by_userkey = mock.Mock(
        side_effect=[{}, {"email": "a@x.io"}, {"email": "b@x.io"}]
    )
    gateway = gateway_with_client(client)

    def lookup(cached: bool) -> str | None:
        return gateway.get_user_email(
            variant=ConfluenceUserEmailVariant.USERKEY, user="key-1", cached=cached
        )

    assert lookup(cached=True) is None
    assert lookup(cached=True) is None
    assert lookup(cached=False) == "a@x.io"
    assert lookup(cached=False) == "b@x.io"
    assert lookup(cached=True) is None
    assert client.get_user_details_by_userkey.call_count == 3


def test_listed_user_email_uses_the_username_lookup() -> None:
    source_operations._USERNAME_TO_EMAIL_CACHE.clear()
    client = mock.Mock(spec=_OnyxConfluence)
    client._url = _WIKI_BASE
    client.get_mobile_parameters = mock.Mock(
        return_value={"email": "alice@example.com"}
    )

    email = gateway_with_client(client).get_listed_user_email(username="alice")

    assert email == "alice@example.com"
    client.get_mobile_parameters.assert_called_once_with("alice")


@pytest.mark.usefixtures("fake_clock")
def test_a_dropped_connection_is_retried() -> None:
    dropped = requests.ConnectionError(
        ProtocolError("Connection aborted.", ConnectionResetError(104, "reset"))
    )
    sdk = _sdk_client()
    sdk.session.get.side_effect = [dropped, _response(200, b"file bytes")]
    gateway = gateway_with_client(_transport(sdk), wiki_base=_WIKI_BASE)

    content = gateway.download_attachment(attachment=_ATTACHMENT, parent_content_id="1")

    assert content == b"file bytes"


@pytest.mark.usefixtures("fake_clock")
def test_an_unreachable_site_is_not_retried() -> None:
    sdk = _sdk_client()
    sdk.session.get.side_effect = requests.ConnectionError("unknown host")
    gateway = gateway_with_client(_transport(sdk), wiki_base=_WIKI_BASE)

    with pytest.raises(requests.ConnectionError):
        gateway.download_attachment(attachment=_ATTACHMENT, parent_content_id="1")
    assert sdk.session.get.call_count == 1
