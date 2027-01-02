import datetime
import threading
from collections.abc import Callable
from typing import Any
from unittest import mock

import httplib2
import pytest
import requests
from google.auth.exceptions import RefreshError
from google.oauth2.credentials import Credentials as OAuthCredentials
from google.oauth2.service_account import Credentials as ServiceAccountCredentials
from googleapiclient.errors import HttpError
from googleapiclient.http import HttpRequest

from onyx.connectors.credentials_provider import OnyxStaticCredentialsProvider
from onyx.connectors.exceptions import CredentialExpiredError, UnexpectedValidationError
from onyx.connectors.google_drive import source_operations
from onyx.connectors.google_drive.connector import GoogleDriveConnector
from onyx.connectors.google_drive.file_retrieval import (
    DriveFileFieldType,
    get_files_by_web_view_links_batch,
)
from onyx.connectors.google_drive.models import GoogleDriveAuth, GoogleSharedDrive
from onyx.connectors.google_drive.source_operations import (
    DriveCorpus,
    GoogleDriveHttpError,
    GoogleDriveRefreshError,
    GoogleDriveSourceOperations,
)
from onyx.connectors.google_utils import google_utils
from onyx.connectors.google_utils.google_auth import GoogleUnreachableError
from onyx.connectors.google_utils.google_utils import TRANSIENT_CONNECTION_ERRORS
from onyx.connectors.google_utils.shared_constants import (
    DB_CREDENTIALS_DICT_TOKEN_KEY,
    DB_CREDENTIALS_PRIMARY_ADMIN_KEY,
    GoogleCredentialKind,
)
from onyx.connectors.interfaces import CredentialsProviderInterface, SourceApiLimiter
from onyx.connectors.models import (
    ConnectorMissingCredentialError,
    ConnectorStopSignal,
)
from onyx.utils.retry_wrapper import retry_builder

_ADMIN = "admin@co.com"


@pytest.fixture(autouse=True)
def _no_retry_wait() -> Any:
    """Retries of transient Drive errors do not wait in these tests."""
    with (
        mock.patch.object(
            source_operations,
            "_retry_transient_drive_call",
            retry_builder(
                tries=3,
                delay=0,
                jitter=0,
                exceptions=(HttpError, *TRANSIENT_CONNECTION_ERRORS),
                retry_if=source_operations._is_transient_drive_error,
            ),
        ),
        mock.patch.object(
            source_operations,
            "_retry_transient_batch_calls",
            retry_builder(
                tries=3,
                delay=0,
                jitter=0,
                exceptions=source_operations._TransientBatchCalls,
            ),
        ),
    ):
        yield


_CREDENTIALS = {
    DB_CREDENTIALS_DICT_TOKEN_KEY: "{}",
    DB_CREDENTIALS_PRIMARY_ADMIN_KEY: _ADMIN,
}
_REFRESHED = {DB_CREDENTIALS_DICT_TOKEN_KEY: '{"token": "new"}'}
_RATE_LIMIT_BODY = (
    b'{"error": {"errors": [{"reason": "userRateLimitExceeded"}], '
    b'"message": "userRateLimitExceeded"}}'
)
_DISABLED_API_BODY = (
    b'{"error": {"errors": [{"reason": "accessNotConfigured"}], '
    b'"message": "Drive API has not been used in project 1"}}'
)


def _http_error(status: int, body: bytes = b"{}") -> HttpError:
    return HttpError(httplib2.Response({"status": status}), body)


def _provider(credentials: dict[str, str]) -> mock.Mock:
    provider = mock.Mock(spec=CredentialsProviderInterface)
    provider.get_credentials.return_value = credentials
    provider.__enter__ = mock.Mock(return_value=provider)
    provider.__exit__ = mock.Mock(return_value=None)
    return provider


def _gateway(
    provider: CredentialsProviderInterface | None = None,
) -> GoogleDriveSourceOperations:
    return GoogleDriveSourceOperations(
        credentials_provider=provider
        or OnyxStaticCredentialsProvider(None, "google_drive", dict(_CREDENTIALS))
    )


def _patch_creds(
    creds: object, refreshed: dict[str, str] | None = None
) -> "mock._patch[mock.MagicMock]":
    return mock.patch.object(
        source_operations, "get_google_creds", return_value=(creds, refreshed)
    )


def test_authenticate_writes_a_refreshed_token_back() -> None:
    """A refreshed OAuth token reaches the credentials provider (which the
    checks runner backs with the database) and the caller."""
    provider = _provider(dict(_CREDENTIALS))
    gateway = _gateway(provider)

    with _patch_creds(mock.Mock(spec=OAuthCredentials), _REFRESHED) as get_creds:
        auth = gateway.authenticate()
        gateway.authenticate()

    assert auth.kind == GoogleCredentialKind.OAUTH
    assert auth.primary_admin_email == _ADMIN
    assert auth.refreshed_credential_json == _REFRESHED
    provider.set_credentials.assert_called_once_with(_REFRESHED)
    get_creds.assert_called_once()
    provider.__enter__.assert_called_once()


def test_authenticate_reports_a_service_account() -> None:
    gateway = _gateway()

    with _patch_creds(mock.Mock(spec=ServiceAccountCredentials)):
        auth = gateway.authenticate()

    assert auth.kind == GoogleCredentialKind.SERVICE_ACCOUNT
    assert auth.refreshed_credential_json is None


def test_authenticate_requires_the_primary_admin() -> None:
    gateway = _gateway(_provider({DB_CREDENTIALS_DICT_TOKEN_KEY: "{}"}))

    with pytest.raises(ConnectorMissingCredentialError):
        gateway.authenticate()


def test_failed_token_refresh_leaves_as_a_gateway_error() -> None:
    gateway = _gateway()

    with mock.patch.object(
        source_operations,
        "get_google_creds",
        side_effect=RefreshError("unauthorized_client: Client is unauthorized"),
    ):
        with pytest.raises(GoogleDriveRefreshError, match="unauthorized_client"):
            gateway.authenticate()


def test_a_token_refresh_with_no_answer_leaves_untranslated() -> None:
    """Indexing's retries and the sign-in check expect a connection error."""
    gateway = _gateway()

    with mock.patch.object(
        source_operations,
        "get_google_creds",
        side_effect=GoogleUnreachableError("no answer"),
    ):
        with pytest.raises(GoogleUnreachableError):
            gateway.authenticate()


def test_connector_returns_the_refreshed_token_for_persistence() -> None:
    connector = GoogleDriveConnector(include_my_drives=True)

    with _patch_creds(mock.Mock(spec=OAuthCredentials), _REFRESHED):
        refreshed = connector.load_credentials(dict(_CREDENTIALS))

    assert refreshed == _REFRESHED
    assert connector.is_service_account is False
    assert connector.include_files_shared_with_me is False


def test_service_account_connector_includes_shared_files() -> None:
    connector = GoogleDriveConnector(include_my_drives=True)

    with _patch_creds(mock.Mock(spec=ServiceAccountCredentials)):
        connector.load_credentials(dict(_CREDENTIALS))

    assert connector.is_service_account is True
    assert connector.include_files_shared_with_me is True


@pytest.mark.parametrize(
    "body,reasons,access_denied",
    [
        (_DISABLED_API_BODY, ("accessNotConfigured",), True),
        # Google reports some rate limits as a 403; those are not denials.
        (_RATE_LIMIT_BODY, ("userRateLimitExceeded",), False),
    ],
)
def test_http_errors_leave_as_gateway_errors(
    body: bytes, reasons: tuple[str, ...], access_denied: bool
) -> None:
    gateway = _gateway()
    service = mock.Mock()
    service.files.return_value.get.return_value.execute.side_effect = _http_error(
        403, body
    )

    with mock.patch.object(GoogleDriveSourceOperations, "_drive", return_value=service):
        with pytest.raises(GoogleDriveHttpError) as raised:
            gateway.get_root_folder_id(user_email=_ADMIN)

    assert raised.value.status_code == 403
    assert raised.value.reasons == reasons
    assert raised.value.access_denied is access_denied
    assert isinstance(raised.value.__cause__, HttpError)


def test_generator_operations_translate_errors_raised_while_iterating() -> None:
    gateway = _gateway()

    def _failing_listing(**_kwargs: Any) -> Any:
        raise _http_error(404)
        yield

    with (
        mock.patch.object(GoogleDriveSourceOperations, "_drive"),
        mock.patch.object(
            source_operations,
            "execute_paginated_retrieval",
            side_effect=_failing_listing,
        ),
    ):
        listing = gateway.list_named_drives(
            user_email=_ADMIN, use_domain_admin_access=True
        )
        with pytest.raises(GoogleDriveHttpError) as raised:
            next(listing)

    assert raised.value.status_code == 404


def test_list_named_drives_reads_each_drive_id_and_name() -> None:
    gateway = _gateway()
    pages = [{"id": "d1", "name": "Engineering"}, {"id": "d2"}]

    with (
        mock.patch.object(GoogleDriveSourceOperations, "_drive"),
        mock.patch.object(
            source_operations,
            "execute_paginated_retrieval",
            side_effect=lambda **_kwargs: iter(pages),
        ) as retrieval,
    ):
        drives = list(
            gateway.list_named_drives(user_email=_ADMIN, use_domain_admin_access=True)
        )

    assert drives == [
        GoogleSharedDrive(id="d1", name="Engineering"),
        GoogleSharedDrive(id="d2", name=""),
    ]
    assert retrieval.call_args.kwargs["fields"] == "drives(id, name),nextPageToken"
    assert retrieval.call_args.kwargs["useDomainAdminAccess"] is True


def test_get_file_reads_a_denied_file_as_missing() -> None:
    gateway = _gateway()
    service = mock.Mock()
    service.files.return_value.get.return_value.execute.side_effect = _http_error(404)

    with mock.patch.object(GoogleDriveSourceOperations, "_drive", return_value=service):
        assert gateway.get_file(user_email=_ADMIN, file_id="f", fields="id") is None


@pytest.mark.parametrize(
    "variant,drive_id,expected",
    [
        (DriveCorpus.USER, None, {"corpora": "user"}),
        (
            DriveCorpus.DRIVE,
            "d1",
            {
                "corpora": "drive",
                "driveId": "d1",
                "supportsAllDrives": True,
                "includeItemsFromAllDrives": True,
            },
        ),
        (
            DriveCorpus.ALL_DRIVES,
            None,
            {
                "corpora": "allDrives",
                "supportsAllDrives": True,
                "includeItemsFromAllDrives": True,
            },
        ),
    ],
)
def test_list_files_sends_the_corpus_of_its_variant(
    variant: DriveCorpus, drive_id: str | None, expected: dict[str, object]
) -> None:
    gateway = _gateway()

    with (
        mock.patch.object(GoogleDriveSourceOperations, "_drive"),
        mock.patch.object(
            source_operations, "execute_paginated_retrieval", return_value=iter([])
        ) as retrieval,
    ):
        list(
            gateway.list_files(
                variant=variant,
                user_email=_ADMIN,
                drive_id=drive_id,
                query="trashed = false",
                fields="nextPageToken, files(id)",
            )
        )

    kwargs = retrieval.call_args.kwargs
    assert {key: kwargs[key] for key in expected} == expected
    if variant == DriveCorpus.USER:
        assert "supportsAllDrives" not in kwargs


def test_list_files_requires_a_drive_id_for_a_drive_listing() -> None:
    with pytest.raises(ValueError):
        next(
            _gateway().list_files(
                variant=DriveCorpus.DRIVE,
                user_email=_ADMIN,
                fields="nextPageToken, files(id)",
            )
        )


def test_list_files_requires_its_variant() -> None:
    with pytest.raises(TypeError, match="variant"):
        _gateway().list_files(  # ty: ignore[missing-argument]
            user_email=_ADMIN, fields="nextPageToken, files(id)"
        )


def _run_in_threads(count: int, target: Any) -> list[Any]:
    results: list[Any] = [None] * count

    def run(index: int) -> None:
        results[index] = target()

    threads = [threading.Thread(target=run, args=(i,)) for i in range(count)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    return results


def test_a_user_is_impersonated_once_for_every_thread() -> None:
    """One credential per user, so one token request per user for the process.
    Each thread still gets its own client, which is not thread-safe."""
    gateway = _gateway()
    base = mock.Mock(spec=ServiceAccountCredentials)
    base.with_subject.side_effect = lambda email: mock.Mock(name=email)
    with (
        mock.patch.object(GoogleDriveSourceOperations, "_creds", return_value=base),
        mock.patch.object(
            source_operations,
            "build_google_service",
            side_effect=lambda _service, creds: mock.Mock(creds=creds),
        ) as build,
    ):
        clients = _run_in_threads(4, lambda: gateway._drive("a@co.com"))
        other = gateway._drive("b@co.com")

    assert base.with_subject.call_args_list == [
        mock.call("a@co.com"),
        mock.call("b@co.com"),
    ]
    assert len({id(client) for client in clients}) == 4
    assert len({id(client.creds) for client in clients}) == 1
    assert other.creds is not clients[0].creds
    assert build.call_count == 5


@pytest.mark.parametrize(
    ("client_for", "factory", "limit"),
    [
        (
            GoogleDriveSourceOperations._drive,
            "build_google_service",
            "_MAX_DRIVE_CLIENTS_PER_THREAD",
        ),
        (
            GoogleDriveSourceOperations._docs_session,
            "AuthorizedSession",
            "_MAX_DOCS_SESSIONS_PER_THREAD",
        ),
    ],
)
def test_a_thread_reuses_its_clients_and_closes_old_ones(
    client_for: Callable[[GoogleDriveSourceOperations, str], Any],
    factory: str,
    limit: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A group sync acts as every Workspace user. A thread that kept a client
    for each of them would run the worker out of memory."""
    monkeypatch.setattr(source_operations, limit, 2)
    gateway = _gateway()
    created: list[mock.Mock] = []

    def new_client(*_args: object) -> mock.Mock:
        created.append(mock.Mock())
        return created[-1]

    with (
        mock.patch.object(GoogleDriveSourceOperations, "_impersonated"),
        mock.patch.object(source_operations, factory, side_effect=new_client),
    ):
        first = client_for(gateway, "a@co.com")
        assert client_for(gateway, "a@co.com") is first
        client_for(gateway, "b@co.com")
        assert client_for(gateway, "a@co.com") is first
        client_for(gateway, "c@co.com")
        assert client_for(gateway, "a@co.com") is first

        client_a, client_b, client_c = created
        client_b.close.assert_called_once()
        client_a.close.assert_not_called()
        client_c.close.assert_not_called()

        assert client_for(gateway, "b@co.com") is not client_b


def test_each_listing_page_uses_the_client_of_the_thread_that_reads_it() -> None:
    """The parallel crawl resumes a listing on any of its threads. The thread
    that read the last page can close its client meanwhile."""
    gateway = _gateway()
    pages = iter(
        [{"files": [{"id": "f1"}], "nextPageToken": "p2"}, {"files": [{"id": "f2"}]}]
    )
    clients: list[mock.MagicMock] = []

    def new_client(*_args: object) -> mock.MagicMock:
        client = mock.MagicMock()
        client.files().list.return_value.execute.side_effect = lambda: next(pages)
        clients.append(client)
        return client

    with (
        mock.patch.object(GoogleDriveSourceOperations, "_impersonated"),
        mock.patch.object(
            source_operations, "build_google_service", side_effect=new_client
        ),
    ):
        folders = gateway.list_folders_with_permissions(user_email="a@co.com")
        read = [
            _run_in_threads(1, lambda: next(folders))[0],
            _run_in_threads(1, lambda: next(folders))[0],
        ]

    assert read == [{"id": "f1"}, {"id": "f2"}]
    assert [client.files().list.call_count for client in clients] == [1, 1]


def _wait_for_second_caller(arrived: threading.Event, calls: list[object]) -> None:
    """The first caller waits a short time for a second one. Without a lock
    around the call, the second caller arrives and both calls run."""
    calls.append(object())
    if len(calls) == 1:
        arrived.wait(timeout=0.5)
    else:
        arrived.set()


def test_racing_threads_impersonate_a_user_once() -> None:
    gateway = _gateway()
    base = mock.Mock(spec=ServiceAccountCredentials)
    arrived = threading.Event()
    calls: list[object] = []

    def with_subject(email: str) -> mock.Mock:
        _wait_for_second_caller(arrived, calls)
        return mock.Mock(name=email)

    base.with_subject.side_effect = with_subject
    with mock.patch.object(GoogleDriveSourceOperations, "_creds", return_value=base):
        results = _run_in_threads(2, lambda: gateway._impersonated("a@co.com"))

    assert base.with_subject.call_count == 1
    assert results[0] is results[1]


def test_threads_that_share_a_credential_refresh_its_token_once() -> None:
    """Threads that find no token wait for one refresh. A later refresh with
    an unchanged token, as after a 401, still runs."""
    gateway = _gateway()
    creds = OAuthCredentials(token=None, refresh_token="refresh")
    arrived = threading.Event()
    calls: list[object] = []

    def fake_refresh(self: OAuthCredentials, _request: object) -> None:
        _wait_for_second_caller(arrived, calls)
        self.token = f"token-{len(calls)}"
        self.expiry = datetime.datetime.now(datetime.UTC).replace(
            tzinfo=None
        ) + datetime.timedelta(hours=1)

    with (
        mock.patch.object(GoogleDriveSourceOperations, "_creds", return_value=creds),
        mock.patch.object(
            OAuthCredentials, "refresh", autospec=True, side_effect=fake_refresh
        ),
    ):
        shared = gateway._impersonated("a@co.com")
        _run_in_threads(
            2,
            lambda: shared.before_request(
                mock.Mock(), "GET", "https://example.com", {}
            ),
        )
        assert len(calls) == 1
        assert shared.token == "token-1"

        shared.refresh(mock.Mock())
        assert len(calls) == 2
        assert shared.token == "token-2"


@pytest.mark.parametrize("operation", ["download", "export"])
def test_a_rate_limited_download_is_retried_past_the_quota_window(
    operation: str,
) -> None:
    """The media download retries a rate limit for only a few seconds. Google's
    quotas refill within a minute, so the gateway retries longer."""
    gateway = _gateway()
    waits: list[float] = []
    outcomes: list[Exception | bytes] = [
        _http_error(403, _RATE_LIMIT_BODY),
        _http_error(429),
        b"content",
    ]

    def download(*_args: object) -> bytes:
        outcome = outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    with (
        mock.patch.object(GoogleDriveSourceOperations, "_drive"),
        mock.patch.object(source_operations, "_download", side_effect=download),
        mock.patch("time.sleep", side_effect=waits.append),
    ):
        if operation == "download":
            content = gateway.download_file(
                user_email=_ADMIN, file_id="f1", size_threshold=100
            )
        else:
            content = gateway.export_file(
                user_email=_ADMIN,
                file_id="f1",
                mime_type="text/plain",
                size_threshold=100,
            )

    assert content == b"content"
    assert len(waits) == 2


def test_a_download_error_that_is_not_a_rate_limit_is_not_retried() -> None:
    gateway = _gateway()
    with (
        mock.patch.object(GoogleDriveSourceOperations, "_drive"),
        mock.patch.object(
            source_operations, "_download", side_effect=_http_error(404)
        ) as download,
        mock.patch("time.sleep"),
        pytest.raises(GoogleDriveHttpError),
    ):
        gateway.download_file(user_email=_ADMIN, file_id="f1", size_threshold=100)

    assert download.call_count == 1


def test_download_retries_outlast_one_minute() -> None:
    waits = [
        min(
            source_operations._DOWNLOAD_RETRY_DELAY_SECONDS * 2**attempt,
            source_operations._DOWNLOAD_RETRY_MAX_DELAY_SECONDS,
        )
        for attempt in range(source_operations._DOWNLOAD_TRIES - 1)
    ]
    assert sum(waits) > 60


class _RecordingLimiter(SourceApiLimiter):
    def __init__(self) -> None:
        self.bulk: list[bool] = []
        self.spent: list[tuple[str, int, str | None]] = []
        self.request_counts: list[int] = []
        self.reported: list[tuple[str, str | None, bool]] = []
        self.report_counts: list[int] = []

    def acquire(
        self,
        api: str,
        cost: int,
        user: str | None = None,
        request_count: int = 1,
        *,
        bulk: bool = False,
    ) -> None:
        self.bulk.append(bulk)
        self.spent.append((api, cost, user))
        self.request_counts.append(request_count)

    def report_rate_limit(
        self, api: str, user: str | None, user_scope: bool, count: int = 1
    ) -> None:
        self.reported.append((api, user, user_scope))
        self.report_counts.append(count)


def _limited_gateway(
    kind: GoogleCredentialKind = GoogleCredentialKind.SERVICE_ACCOUNT,
) -> tuple[GoogleDriveSourceOperations, _RecordingLimiter]:
    gateway = _gateway()
    gateway._cached_auth = GoogleDriveAuth(
        kind=kind, primary_admin_email="admin@co.com"
    )
    limiter = _RecordingLimiter()
    source_operations.attach_source_api_limiter(gateway, limiter)
    return gateway, limiter


def test_each_list_page_spends_list_units_before_its_request() -> None:
    gateway, limiter = _limited_gateway()
    pages = [
        {"files": [{"id": "1"}], "nextPageToken": "t"},
        {"files": [{"id": "2"}]},
    ]
    drive = mock.MagicMock()
    drive.files.return_value.list.return_value.execute.side_effect = pages

    with mock.patch.object(GoogleDriveSourceOperations, "_drive", return_value=drive):
        files = list(
            gateway.list_files(
                variant=DriveCorpus.USER,
                user_email="a@co.com",
                fields="nextPageToken, files(id)",
            )
        )

    assert files == [{"id": "1"}, {"id": "2"}]
    assert limiter.spent == [("drive", 100, "a@co.com")] * 2
    assert limiter.bulk == [False] * 2
    assert limiter.reported == []


def test_reads_downloads_and_docs_spend_their_own_costs() -> None:
    gateway, limiter = _limited_gateway()
    with (
        mock.patch.object(GoogleDriveSourceOperations, "_drive"),
        mock.patch.object(source_operations, "_download", return_value=b"x"),
    ):
        gateway.get_file(user_email="a@co.com", file_id="f", fields="id")
        gateway.download_file(user_email="a@co.com", file_id="f", size_threshold=10)
        gateway.export_file(
            user_email="b@co.com",
            file_id="f",
            mime_type="text/plain",
            size_threshold=10,
        )

    assert limiter.spent == [
        ("drive", 5, "a@co.com"),
        ("drive", 200, "a@co.com"),
        ("drive", 200, "b@co.com"),
    ]
    # Content reads wait after the other calls; a metadata read does not.
    assert limiter.bulk == [False, True, True]


@pytest.mark.parametrize(
    ("status", "body", "user_scope"),
    [
        (403, _RATE_LIMIT_BODY, True),
        (429, b"{}", False),
    ],
)
def test_a_rate_limit_answer_is_reported_with_its_scope(
    status: int, body: bytes, user_scope: bool
) -> None:
    gateway, limiter = _limited_gateway()
    with (
        mock.patch.object(GoogleDriveSourceOperations, "_drive"),
        mock.patch.object(
            source_operations, "_download", side_effect=_http_error(status, body)
        ),
        mock.patch("time.sleep"),
        pytest.raises(GoogleDriveHttpError),
    ):
        gateway.download_file(user_email="a@co.com", file_id="f", size_threshold=10)

    # Each try spends and reports: the limiter cuts on the refused share.
    tries = source_operations._DOWNLOAD_TRIES
    assert limiter.spent == [("drive", 200, "a@co.com")] * tries
    assert limiter.reported == [("drive", "a@co.com", user_scope)] * tries


@pytest.mark.parametrize("operation", ["download", "export"])
def test_a_download_that_recovers_reports_and_spends_each_try(
    operation: str,
) -> None:
    gateway, limiter = _limited_gateway()
    outcomes: list[Exception | bytes] = [
        _http_error(429),
        _http_error(403, _RATE_LIMIT_BODY),
        _http_error(429),
        b"content",
    ]

    def download(*_args: object) -> bytes:
        outcome = outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    with (
        mock.patch.object(GoogleDriveSourceOperations, "_drive"),
        mock.patch.object(source_operations, "_download", side_effect=download),
        mock.patch("time.sleep"),
    ):
        if operation == "download":
            content = gateway.download_file(
                user_email="a@co.com", file_id="f", size_threshold=10
            )
        else:
            content = gateway.export_file(
                user_email="a@co.com",
                file_id="f",
                mime_type="text/plain",
                size_threshold=10,
            )

    assert content == b"content"
    assert limiter.spent == [("drive", 200, "a@co.com")] * 4
    assert limiter.reported == [
        ("drive", "a@co.com", False),
        ("drive", "a@co.com", True),
        ("drive", "a@co.com", False),
    ]


class _ScriptedHttp:
    """An httplib2-like http object that gives one scripted answer for each
    request: a (status, body) pair, or an error to raise."""

    def __init__(self, answers: list[tuple[int, bytes] | Exception]) -> None:
        self.answers = answers
        self.requests = 0

    def request(self, *_args: object, **_kwargs: object) -> tuple[Any, bytes]:
        self.requests += 1
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        status, body = answer
        return (
            httplib2.Response({"status": status, "content-length": str(len(body))}),
            body,
        )


def _download_through(http: _ScriptedHttp) -> tuple[bytes, _RecordingLimiter]:
    """Downloads a file through the real media download over ``http``."""
    gateway, limiter = _limited_gateway()
    drive = mock.Mock()
    drive.files.return_value.get_media.return_value = HttpRequest(
        http, lambda _resp, content: content, "https://drive.test/files/f?alt=media"
    )
    with (
        mock.patch.object(GoogleDriveSourceOperations, "_drive", return_value=drive),
        mock.patch("time.sleep"),
    ):
        content = gateway.download_file(
            user_email="a@co.com", file_id="f", size_threshold=100
        )
    return content, limiter


@pytest.mark.parametrize(
    "rate_limit", [(429, b"{}"), (403, _RATE_LIMIT_BODY)], ids=["429", "403"]
)
def test_the_media_download_does_not_hide_a_rate_limit_from_the_limiter(
    rate_limit: tuple[int, bytes],
) -> None:
    """googleapiclient's own retry would get past the rate limit unseen. The
    gateway's retry reports it and spends for each try."""
    http = _ScriptedHttp([rate_limit, (200, b"content")])

    content, limiter = _download_through(http)

    assert content == b"content"
    assert http.requests == 2
    assert limiter.spent == [("drive", 200, "a@co.com")] * 2
    assert limiter.reported == [("drive", "a@co.com", rate_limit[0] == 403)]


@pytest.mark.parametrize(
    "failure",
    [ConnectionResetError("reset"), TimeoutError("timed out"), (503, b"{}")],
    ids=["reset", "timeout", "503"],
)
def test_the_media_download_retries_a_lost_connection_or_server_error(
    failure: tuple[int, bytes] | Exception,
) -> None:
    http = _ScriptedHttp([failure, (200, b"content")])

    content, limiter = _download_through(http)

    assert content == b"content"
    assert http.requests == 2
    assert limiter.reported == []


def test_an_access_error_is_not_reported_as_a_rate_limit() -> None:
    gateway, limiter = _limited_gateway()
    drive = mock.MagicMock()
    drive.files.return_value.get.return_value.execute.side_effect = _http_error(404)

    with mock.patch.object(GoogleDriveSourceOperations, "_drive", return_value=drive):
        assert gateway.get_file(user_email="a@co.com", file_id="f", fields="id") is None

    assert limiter.spent == [("drive", 5, "a@co.com")]
    assert limiter.reported == []


def test_an_oauth_credential_spends_and_reports_as_the_user_who_granted_it() -> None:
    """Google charges every call of an OAuth credential to its user, whatever
    user the caller names."""
    gateway, limiter = _limited_gateway(GoogleCredentialKind.OAUTH)
    with (
        mock.patch.object(GoogleDriveSourceOperations, "_drive"),
        mock.patch.object(
            source_operations,
            "_download",
            side_effect=[_http_error(403, _RATE_LIMIT_BODY), b"x"],
        ),
        mock.patch("time.sleep"),
    ):
        gateway.get_file(user_email="b@co.com", file_id="f", fields="id")
        gateway.download_file(user_email="b@co.com", file_id="f", size_threshold=10)

    assert [user for _, _, user in limiter.spent] == ["admin@co.com"] * 3
    assert limiter.reported == [("drive", "admin@co.com", True)]


class _ScopedBatch:
    """Answers each request of a batch with the scripted answer for it."""

    def __init__(
        self,
        callback: Any,
        answers: list[Exception | None],
    ) -> None:
        self._callback = callback
        self._answers = answers
        self._keys: list[str] = []

    def add(self, _request: Any, request_id: str) -> None:
        self._keys.append(request_id)

    def execute(self) -> None:
        for key, answer in zip(self._keys, self._answers, strict=True):
            if answer is None:
                self._callback(key, {"id": key}, None)
            else:
                self._callback(key, None, answer)


def test_a_batch_reports_each_refused_call_by_scope() -> None:
    gateway, limiter = _limited_gateway()
    project_limit = _http_error(429)
    user_limit = _http_error(403, _RATE_LIMIT_BODY)
    answers: list[Exception | None] = [
        None,
        project_limit,
        user_limit,
        project_limit,
        _http_error(404),
    ]
    drive = mock.MagicMock()
    drive.new_batch_http_request.side_effect = lambda callback: _ScopedBatch(
        callback, answers
    )

    # One try: this test reads the reports of the first batch.
    with (
        mock.patch.object(GoogleDriveSourceOperations, "_drive", return_value=drive),
        mock.patch.object(
            source_operations,
            "_retry_transient_batch_calls",
            retry_builder(tries=1, exceptions=source_operations._TransientBatchCalls),
        ),
    ):
        gateway.batch_get_files(
            user_email="a@co.com",
            file_ids_by_key={f"k{i}": f"f{i}" for i in range(5)},
            fields="id",
        )

    assert sorted(zip(limiter.reported, limiter.report_counts, strict=True)) == [
        (("drive", "a@co.com", False), 2),
        (("drive", "a@co.com", True), 1),
    ]


def test_a_refused_batch_reports_each_of_its_calls() -> None:
    gateway, limiter = _limited_gateway()
    drive = mock.MagicMock()
    batch = mock.MagicMock()
    batch.execute.side_effect = _http_error(429)
    drive.new_batch_http_request.return_value = batch

    with (
        mock.patch.object(GoogleDriveSourceOperations, "_drive", return_value=drive),
        mock.patch("time.sleep"),
        pytest.raises(GoogleDriveHttpError),
    ):
        gateway.batch_get_files(
            user_email="a@co.com",
            file_ids_by_key={f"k{i}": f"f{i}" for i in range(3)},
            fields="id",
        )

    assert limiter.reported
    assert set(limiter.reported) == {("drive", "a@co.com", False)}
    assert set(limiter.report_counts) == {3}


def test_a_stop_while_validation_waits_for_the_budget_is_not_a_validation_error() -> (
    None
):
    """A validation error pauses the pair. A stop is not one."""
    connector = GoogleDriveConnector(include_my_drives=True)
    ops = mock.MagicMock(spec=GoogleDriveSourceOperations)
    ops.list_files.side_effect = ConnectorStopSignal("stop")
    connector._ops = ops
    connector._primary_admin_email = "admin@co.com"

    with pytest.raises(ConnectorStopSignal):
        connector.validate_connector_settings()


def test_a_gateway_with_no_limiter_calls_google_directly() -> None:
    gateway = _gateway()
    drive = mock.MagicMock()
    drive.files.return_value.get.return_value.execute.return_value = {"id": "f"}

    with mock.patch.object(GoogleDriveSourceOperations, "_drive", return_value=drive):
        assert gateway.get_file(user_email="a@co.com", file_id="f", fields="id") == {
            "id": "f"
        }


_DOCS_PER_USER_BODY = (
    b'{"error": {"code": 429, "status": "RESOURCE_EXHAUSTED", "details": [{'
    b'"@type": "type.googleapis.com/google.rpc.ErrorInfo", '
    b'"reason": "RATE_LIMIT_EXCEEDED", "metadata": {'
    b'"quota_limit": "ReadRequestsPerMinutePerUser", '
    b'"quota_metric": "docs.googleapis.com/read_requests"}}]}}'
)
_DOCS_PER_PROJECT_BODY = _DOCS_PER_USER_BODY.replace(
    b"ReadRequestsPerMinutePerUser", b"ReadRequestsPerMinutePerProject"
)


@pytest.mark.parametrize(
    ("body", "user_scope"),
    [(_DOCS_PER_USER_BODY, True), (_DOCS_PER_PROJECT_BODY, False), (b"{}", False)],
)
def test_a_429_that_names_a_per_user_quota_cuts_only_that_user(
    body: bytes, user_scope: bool
) -> None:
    """A 429 has no userRateLimitExceeded reason. The quota metadata says if
    the limit is the user's or the project's."""
    gateway, limiter = _limited_gateway()
    with (
        mock.patch.object(GoogleDriveSourceOperations, "_drive"),
        mock.patch.object(
            source_operations, "_download", side_effect=_http_error(429, body)
        ),
        mock.patch("time.sleep"),
        pytest.raises(GoogleDriveHttpError),
    ):
        gateway.download_file(user_email="a@co.com", file_id="f", size_threshold=10)

    assert set(limiter.reported) == {("drive", "a@co.com", user_scope)}


def test_a_docs_fetch_that_recovers_reports_and_spends_each_try() -> None:
    gateway, limiter = _limited_gateway()
    responses: list[mock.MagicMock] = []
    for status in (429, 429, 429, 200):
        response = mock.MagicMock()
        response.__enter__.return_value = response
        if status == 200:
            response.iter_content.return_value = [b'{"title": "t"}']
        else:
            error_response = requests.Response()
            error_response.status_code = status
            error_response._content = _DOCS_PER_USER_BODY
            response.raise_for_status.side_effect = requests.HTTPError(
                response=error_response
            )
        responses.append(response)
    session = mock.Mock()
    session.get.side_effect = responses

    with (
        mock.patch.object(
            GoogleDriveSourceOperations, "_docs_session", return_value=session
        ),
        mock.patch("time.sleep"),
    ):
        doc = gateway.fetch_google_doc(
            user_email="a@co.com", doc_id="d", max_response_bytes=1000
        )

    assert doc == {"title": "t"}
    assert [api for api, _, _ in limiter.spent] == ["docs"] * 4
    assert limiter.bulk == [True] * 4
    assert limiter.reported == [("docs", "a@co.com", True)] * 3


def test_a_batch_read_spends_one_read_for_each_file() -> None:
    gateway, limiter = _limited_gateway()
    with mock.patch.object(GoogleDriveSourceOperations, "_drive"):
        gateway.batch_get_files(
            user_email="a@co.com",
            file_ids_by_key={"k1": "f1", "k2": "f2", "k3": "f3"},
            fields="id",
        )

    assert limiter.spent == [("drive", 15, "a@co.com")]
    # The requests quota model counts three requests.
    assert limiter.request_counts == [3]


def test_drive_and_member_listings_spend_list_units() -> None:
    gateway, limiter = _limited_gateway()
    drive = mock.MagicMock()
    drive.drives.return_value.list.return_value.execute.return_value = {
        "drives": [{"id": "d1"}]
    }
    drive.drives.return_value.get.return_value.execute.return_value = {"name": "D"}

    with mock.patch.object(GoogleDriveSourceOperations, "_drive", return_value=drive):
        assert list(
            gateway.list_named_drives(
                user_email="a@co.com", use_domain_admin_access=False
            )
        ) == [GoogleSharedDrive(id="d1", name="")]
        assert (
            gateway.get_shared_drive_name(user_email="a@co.com", drive_id="d1") == "D"
        )

    assert limiter.spent == [("drive", 100, "a@co.com"), ("drive", 5, "a@co.com")]


def _rate_limited_403() -> GoogleDriveHttpError:
    return GoogleDriveHttpError(
        status_code=403,
        reasons=("userRateLimitExceeded",),
        access_denied=False,
        message="User Rate Limit Exceeded",
    )


def test_a_rate_limit_in_validation_is_not_a_permission_error() -> None:
    """A permission error marks the pair invalid. Google's 403 for a rate
    limit is a temporary error."""
    connector = GoogleDriveConnector(include_my_drives=True)
    ops = mock.MagicMock(spec=GoogleDriveSourceOperations)
    ops.list_files.side_effect = _rate_limited_403()
    connector._ops = ops
    connector._primary_admin_email = "admin@co.com"

    with pytest.raises(UnexpectedValidationError):
        connector.validate_connector_settings()


@pytest.mark.parametrize(
    "error",
    [
        GoogleDriveHttpError(
            status_code=503,
            reasons=("backendError",),
            access_denied=False,
            message="Service Unavailable",
        ),
        requests.Timeout("timed out"),
        TimeoutError("timed out"),
        ConnectionResetError("reset"),
    ],
)
def test_a_server_error_in_validation_does_not_pause_the_pair(
    error: Exception,
) -> None:
    """A ConnectorValidationError pauses the pair. A 5xx or a lost connection
    says nothing about its settings."""
    connector = GoogleDriveConnector(include_my_drives=True)
    ops = mock.MagicMock(spec=GoogleDriveSourceOperations)
    ops.list_files.side_effect = error
    connector._ops = ops
    connector._primary_admin_email = "admin@co.com"

    with pytest.raises(UnexpectedValidationError):
        connector.validate_connector_settings()


def test_a_rate_limit_in_the_directory_probe_is_not_a_permission_error() -> None:
    connector = GoogleDriveConnector(include_my_drives=True)
    ops = mock.MagicMock(spec=GoogleDriveSourceOperations)
    ops.get_admin_user.side_effect = _rate_limited_403()
    connector._ops = ops
    connector._primary_admin_email = "admin@co.com"

    with pytest.raises(UnexpectedValidationError):
        connector.probe_directory_admin_permission()


class _FakeBatch:
    """A batch request that answers each added request through the callback,
    or raises ``error`` on execute."""

    def __init__(self, callback: Any, error: Exception | None) -> None:
        self._callback = callback
        self._error = error
        self._ids: list[str] = []

    def add(self, _request: Any, request_id: str) -> None:
        self._ids.append(request_id)

    def execute(self) -> None:
        if self._error is not None:
            raise self._error
        for request_id in self._ids:
            self._callback(request_id, {"id": request_id}, None)


def _batch_service(error: Exception | None) -> mock.MagicMock:
    service = mock.MagicMock()
    service.new_batch_http_request.side_effect = lambda callback: _FakeBatch(
        callback, error
    )
    return service


@pytest.mark.parametrize(
    "error", [ConnectionResetError(104, "reset"), BrokenPipeError(32, "pipe")]
)
def test_a_batch_read_retries_a_lost_connection_with_a_new_client(
    error: Exception,
) -> None:
    """A stale keep-alive socket breaks one batch request. The read is sent
    again from a new Drive client, and the caller gets every file."""
    gateway = _gateway()
    broken = _batch_service(error)
    fresh = _batch_service(None)

    with (
        mock.patch.object(gateway, "_impersonated"),
        mock.patch.object(
            source_operations, "build_google_service", side_effect=[broken, fresh]
        ) as build,
    ):
        result = gateway.batch_get_files(
            user_email=_ADMIN,
            file_ids_by_key={"k1": "f1", "k2": "f2"},
            fields="id",
        )

    assert build.call_count == 2
    assert result.files == {"k1": {"id": "k1"}, "k2": {"id": "k2"}}
    assert result.errors == {}


def test_a_batch_read_retries_a_server_error() -> None:
    gateway = _gateway()
    drive = mock.MagicMock()
    batches = iter(
        [
            _FakeBatch(None, _http_error(503)),
        ]
    )

    def new_batch(callback: Any) -> _FakeBatch:
        return next(batches, None) or _FakeBatch(callback, None)

    drive.new_batch_http_request.side_effect = new_batch

    with mock.patch.object(GoogleDriveSourceOperations, "_drive", return_value=drive):
        result = gateway.batch_get_files(
            user_email=_ADMIN, file_ids_by_key={"k1": "f1"}, fields="id"
        )

    assert result.files == {"k1": {"id": "k1"}}


def test_a_drive_call_that_recovers_reports_and_spends_each_try() -> None:
    gateway, limiter = _limited_gateway()
    drive = mock.MagicMock()
    # The test retry makes three tries.
    drive.files.return_value.get.return_value.execute.side_effect = [
        _http_error(429),
        _http_error(403, _RATE_LIMIT_BODY),
        {"id": "f"},
    ]

    with mock.patch.object(GoogleDriveSourceOperations, "_drive", return_value=drive):
        assert gateway.get_file(user_email="a@co.com", file_id="f", fields="id") == {
            "id": "f"
        }

    assert limiter.spent == [("drive", 5, "a@co.com")] * 3
    assert limiter.reported == [
        ("drive", "a@co.com", False),
        ("drive", "a@co.com", True),
    ]


def test_a_rate_limit_that_outlasts_the_retries_is_no_denial() -> None:
    """A 403 rate limit after the last retry raises as a rate limit. The
    getters do not read it as a file or drive the user cannot see."""
    gateway, limiter = _limited_gateway()
    drive = mock.MagicMock()
    # The test retry makes three tries.
    drive.files.return_value.get.return_value.execute.side_effect = [
        _http_error(429),
        _http_error(403, _RATE_LIMIT_BODY),
        _http_error(403, _RATE_LIMIT_BODY),
    ]
    drive.drives.return_value.get.return_value.execute.side_effect = [
        _http_error(403, _RATE_LIMIT_BODY)
    ] * 3

    with mock.patch.object(GoogleDriveSourceOperations, "_drive", return_value=drive):
        with pytest.raises(GoogleDriveHttpError) as file_error:
            gateway.get_file(user_email="a@co.com", file_id="f", fields="id")
        with pytest.raises(GoogleDriveHttpError) as drive_error:
            gateway.get_shared_drive_name(user_email="a@co.com", drive_id="d")

    assert file_error.value.rate_limited
    assert drive_error.value.rate_limited
    # Each refused try reported to the limiter.
    assert len(limiter.reported) == 6


class _AnsweringBatch:
    """A batch that answers each call from ``answers``: the next error for
    its file id, or the file."""

    def __init__(self, callback: Any, answers: dict[str, list[Exception]]) -> None:
        self._callback = callback
        self._answers = answers
        self._calls: list[tuple[str, str]] = []

    def add(self, request: Any, request_id: str) -> None:
        self._calls.append((request_id, request.file_id))

    def execute(self) -> None:
        for request_id, file_id in self._calls:
            errors = self._answers.get(file_id) or []
            if errors:
                self._callback(request_id, None, errors.pop(0))
            else:
                self._callback(request_id, {"id": file_id}, None)


def _answering_drive(answers: dict[str, list[Exception]]) -> mock.MagicMock:
    drive = mock.MagicMock()

    def get(fileId: str, **_kwargs: Any) -> mock.MagicMock:
        request = mock.MagicMock()
        request.file_id = fileId
        return request

    drive.files.return_value.get.side_effect = get
    drive.new_batch_http_request.side_effect = lambda callback: _AnsweringBatch(
        callback, answers
    )
    return drive


_PROJECT_RATE_LIMIT_BODY = (
    b'{"error": {"errors": [{"reason": "rateLimitExceeded"}], '
    b'"message": "Rate Limit Exceeded"}}'
)


def test_a_batch_read_retries_the_files_that_google_refused_for_the_rate() -> None:
    """Error resolution reads failed documents with batch_get_files. Google
    can refuse single calls of the batch for its rate (403
    rateLimitExceeded). They go again through the limiter, so the document
    does not fail."""
    gateway, limiter = _limited_gateway()
    drive = _answering_drive({"f2": [_http_error(403, _PROJECT_RATE_LIMIT_BODY)]})

    with mock.patch.object(GoogleDriveSourceOperations, "_drive", return_value=drive):
        result = get_files_by_web_view_links_batch(
            gateway,
            "a@co.com",
            [
                "https://drive.google.com/file/d/f1/view",
                "https://drive.google.com/file/d/f2/view",
            ],
            DriveFileFieldType.STANDARD,
        )

    assert result.errors == {}
    assert set(result.files) == {
        "https://drive.google.com/file/d/f1/view",
        "https://drive.google.com/file/d/f2/view",
    }
    # The first batch spends for 2 calls and reports the refusal. The second
    # spends for the one call that Google refused.
    assert limiter.request_counts == [2, 1]
    assert limiter.reported == [("drive", "a@co.com", False)]


def test_a_batch_read_does_not_retry_a_denied_file() -> None:
    gateway, limiter = _limited_gateway()
    drive = _answering_drive({"f2": [_http_error(404)]})

    with mock.patch.object(GoogleDriveSourceOperations, "_drive", return_value=drive):
        result = gateway.batch_get_files(
            user_email="a@co.com", file_ids_by_key={"k1": "f1", "k2": "f2"}, fields="id"
        )

    assert set(result.files) == {"k1"}
    error = result.errors["k2"]
    assert isinstance(error, GoogleDriveHttpError) and error.access_denied
    assert limiter.request_counts == [2]


def test_a_refusal_that_outlasts_the_retries_stays_an_error() -> None:
    gateway, _ = _limited_gateway()
    refusals: list[Exception] = [
        _http_error(429, _PROJECT_RATE_LIMIT_BODY) for _ in range(5)
    ]
    drive = _answering_drive({"f2": refusals})

    with mock.patch.object(GoogleDriveSourceOperations, "_drive", return_value=drive):
        result = gateway.batch_get_files(
            user_email="a@co.com", file_ids_by_key={"k1": "f1", "k2": "f2"}, fields="id"
        )

    assert set(result.files) == {"k1"}
    error = result.errors["k2"]
    assert isinstance(error, GoogleDriveHttpError) and error.rate_limited
    # 3 tries in this test's retry policy.
    assert len(refusals) == 2


def _directory_answers(gateway: GoogleDriveSourceOperations, *answers: Any) -> Any:
    lookup = mock.Mock()
    lookup.execute.side_effect = list(answers)
    directory = mock.Mock()
    directory.users.return_value.get.return_value = lookup
    return mock.patch.object(gateway, "_directory", return_value=directory)


def test_the_admin_lookup_retries_a_server_error() -> None:
    gateway = _gateway()
    with (
        _patch_creds(mock.Mock(spec=OAuthCredentials)),
        _directory_answers(gateway, _http_error(503), {"isAdmin": True}),
    ):
        assert gateway.get_admin_user().is_admin


def _rate_limited() -> HttpError:
    return HttpError(
        httplib2.Response({"status": 403, "retry-after": "30"}), _RATE_LIMIT_BODY
    )


def test_the_admin_lookup_waits_before_the_second_request() -> None:
    gateway = _gateway()
    with (
        _patch_creds(mock.Mock(spec=OAuthCredentials)),
        _directory_answers(gateway, _rate_limited(), {"isAdmin": True}),
        mock.patch.object(google_utils.time, "sleep") as sleep,
    ):
        assert gateway.get_admin_user().is_admin
    (wait,) = sleep.call_args.args
    assert wait >= 30


def test_a_lasting_rate_limit_of_the_admin_lookup_keeps_its_error() -> None:
    gateway = _gateway()
    with (
        _patch_creds(mock.Mock(spec=OAuthCredentials)),
        _directory_answers(gateway, *[_rate_limited() for _ in range(10)]),
        mock.patch.object(google_utils.time, "sleep"),
        pytest.raises(GoogleDriveHttpError) as raised,
    ):
        gateway.get_admin_user()
    assert raised.value.rate_limited
    assert not raised.value.access_denied


def test_an_expired_token_in_validation_stays_credential_expired() -> None:
    connector = GoogleDriveConnector(include_my_drives=True)
    ops = mock.MagicMock(spec=GoogleDriveSourceOperations)
    ops.list_files.side_effect = CredentialExpiredError("token refused")
    connector._ops = ops
    connector._primary_admin_email = "admin@co.com"

    with pytest.raises(CredentialExpiredError, match="token refused"):
        connector.validate_connector_settings()
