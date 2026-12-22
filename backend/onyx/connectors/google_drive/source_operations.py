"""Source operations for the Google Drive connector.

This is the only module in ``google_drive/`` and in the EE Drive permission
sync that imports the Google SDK. Drive operations take the email of the user
to act as: a service account impersonates that user through domain-wide
delegation, and an OAuth credential ignores it and acts as its own user.
Directory operations act as the primary admin. Operations return plain data,
and SDK errors leave the gateway as ``GoogleDriveHttpError`` and
``GoogleDriveRefreshError``. A request that gets no answer raises one of
``GOOGLE_CONNECTION_ERRORS`` untranslated, as indexing's retries expect.
"""

import functools
import inspect
import io
import json
import ssl
import threading
from collections import OrderedDict
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from enum import Enum
from typing import TYPE_CHECKING, Any, ParamSpec, TypeVar, cast

import httplib2
import requests
from google.auth.exceptions import RefreshError, TransportError
from google.auth.transport import Request as GoogleAuthRequest
from google.auth.transport.requests import AuthorizedSession
from google.oauth2.credentials import Credentials as OAuthCredentials
from google.oauth2.service_account import Credentials as ServiceAccountCredentials
from googleapiclient.errors import HttpError
from googleapiclient.http import BatchHttpRequest, MediaIoBaseDownload

from onyx.configs.constants import DocumentSource
from onyx.connectors.capabilities import CredentialCapability
from onyx.connectors.exceptions import CredentialExpiredError, SourceApiError
from onyx.connectors.google_drive.constants import (
    DRIVE_FOLDER_TYPE,
    DRIVE_RESOURCE_KEY_FIELD,
    DRIVE_RESOURCE_KEY_HEADER,
)
from onyx.connectors.google_drive.models import (
    DriveBatchResult,
    GoogleDirectoryUser,
    GoogleDriveAuth,
    GoogleGroupMember,
    GoogleSharedDrive,
)
from onyx.connectors.google_drive.quota import (
    DOCS_READ_UNITS,
    DRIVE_CONTENT_UNITS,
    DRIVE_LIST_UNITS,
    DRIVE_READ_UNITS,
    DriveQuotaApi,
)
from onyx.connectors.google_utils.google_auth import (
    get_google_creds,
    get_integration_token_creds,
)
from onyx.connectors.google_utils.google_utils import (
    TRANSIENT_CONNECTION_ERRORS,
    GoogleFields,
    execute_access_probe,
    execute_paginated_retrieval,
    execute_paginated_retrieval_with_max_pages,
    is_access_denied,
)
from onyx.connectors.google_utils.resources import (
    GoogleService,
    build_google_service,
    get_impersonated_creds,
)
from onyx.connectors.google_utils.shared_constants import (
    DB_CREDENTIALS_PRIMARY_ADMIN_KEY,
    USER_FIELDS,
    GoogleCredentialKind,
    GoogleDriveFileType,
)
from onyx.connectors.interfaces import SourceApiLimiter
from onyx.connectors.models import ConnectorMissingCredentialError
from onyx.connectors.source_operations import (
    OperationConsumes,
    SourceOperations,
    source_operation,
)
from onyx.server.metrics.source_api_metrics import (
    RequestOutcome,
    record_source_api_request,
)
from onyx.utils.logger import setup_logger
from onyx.utils.retry_wrapper import retry_builder

if TYPE_CHECKING:
    # The token source reads the database; connector modules must not
    # import it at load time.
    from onyx.connectors.personal_index.token_source import IntegrationTokenSource

logger = setup_logger()

_P = ParamSpec("_P")
_R = TypeVar("_R")

# Google caps a batch request at 100 calls.
_MAX_BATCH_SIZE = 100
# Extra bytes a download chunk reads past the size threshold, so an oversized
# file is detected without reading all of it.
_CHUNK_SIZE_BUFFER = 64
_DOCS_API_DOCUMENT_URL = "https://docs.googleapis.com/v1/documents/{doc_id}"
_FORMS_API_FORM_URL = "https://forms.googleapis.com/v1/forms/{form_id}"
_DOCS_FETCH_TIMEOUT_SECONDS = 60
# Docs API sessions a thread keeps open, one per user it read as most recently.
_MAX_DOCS_SESSIONS_PER_THREAD = 8
# Drive clients a thread keeps, one per user it acted as most recently. A
# client with an open connection holds about 1 MB, and a listing runs up to
# ADAPTIVE_MAX_WORKERS threads.
_MAX_DRIVE_CLIENTS_PER_THREAD = 2
_DOCS_FETCH_CHUNK_SIZE = 1024 * 1024
# Google's per-minute quotas refill within a minute. These waits add up to more
# than a minute, so a rate-limited call outlasts the window instead of failing
# its document.
_DOCS_FETCH_TRIES = 7
_DOCS_FETCH_RETRY_DELAY_SECONDS = 2
_DOCS_FETCH_RETRY_MAX_DELAY_SECONDS = 32
_DOWNLOAD_TRIES = 8
_DOWNLOAD_RETRY_DELAY_SECONDS = 1
_DOWNLOAD_RETRY_MAX_DELAY_SECONDS = 32
_RATE_LIMIT_REASONS = frozenset({"userRateLimitExceeded", "rateLimitExceeded"})
# The api label of the request metrics for the APIs that the limiter does not
# budget. Drive and Docs use the DriveQuotaApi values.
_ADMIN_API = "admin"
_FORMS_API = "forms"
_DISABLED_API_REASONS = frozenset({"accessNotConfigured", "SERVICE_DISABLED"})

# What a requested target probe needs to decide who should crawl it.
_TARGET_PROBE_FIELDS = "id, mimeType, driveId, owners(emailAddress)"
_DRIVE_MEMBER_FIELDS = "permissions(emailAddress, type, role), nextPageToken"
_GROUP_MEMBER_FIELDS = "members(email, type), nextPageToken"
_GROUP_FIELDS = "groups(email), nextPageToken"
# Only the folder id and its permissions. permissionIds is needed because the
# API sometimes leaves out permissions that it lists by id.
_ABOUT_USER_FIELDS = "user(emailAddress)"
# What the access check needs: an answer, and whether the file is in the trash.
_ACCESS_CHECK_FIELDS = "id, trashed"
_FOLDER_PERMISSION_FIELDS = (
    "nextPageToken, files(id, name, permissionIds, "
    "permissions(id, emailAddress, type, domain, permissionDetails))"
)


class GoogleDriveHttpError(SourceApiError):
    """A Google API request failed with an HTTP error status."""

    def __init__(
        self,
        *,
        status_code: int,
        reasons: tuple[str, ...],
        access_denied: bool,
        message: str,
        method: str | None = None,
        url: str | None = None,
        body: str | None = None,
    ) -> None:
        super().__init__(
            message, status_code=status_code, method=method, url=url, body=body
        )
        # Always set for a Drive error.
        self.status_code: int = status_code
        # The machine-readable reasons Google gave, e.g. "accessNotConfigured"
        # or "teamDriveMembershipRequired".
        self.reasons = reasons
        # A 403 or 404 that is not a rate limit in disguise.
        self.access_denied = access_denied

    @property
    def rate_limited(self) -> bool:
        """A 429, or a 403 that Google uses for a rate limit."""
        return self.status_code == 429 or any(
            reason in _RATE_LIMIT_REASONS for reason in self.reasons
        )

    @property
    def api_disabled(self) -> bool:
        """The API is turned off in the credential's Google Cloud project."""
        return bool(_DISABLED_API_REASONS.intersection(self.reasons))

    @property
    def transient(self) -> bool:
        """Worth a retry: a rate limit or a server error."""
        return self.rate_limited or self.status_code >= 500


class GoogleDriveRefreshError(Exception):
    """Google refused to issue a token: the service account cannot impersonate
    the user, or the OAuth grant is revoked or expired."""


class ExportSizeThresholdExceeded(Exception):
    """A Drive download or export was aborted because it passed the size
    threshold."""


class DriveCorpus(str, Enum):
    """The ``corpora`` of a files.list call. It sets what the caller must be
    allowed to see."""

    # Files the user owns or that are shared with the user.
    USER = "user"
    # One shared drive; the user must be a member.
    DRIVE = "drive"
    # Every drive the user can see.
    ALL_DRIVES = "allDrives"


def _error_reasons(error_details: object) -> tuple[str, ...]:
    if not isinstance(error_details, list):
        return ()
    reasons: list[str] = []
    for detail in error_details:
        reason = detail.get("reason") if isinstance(detail, dict) else None
        if reason:
            reasons.append(str(reason))
    return tuple(reasons)


def _from_http_error(error: HttpError) -> GoogleDriveHttpError:
    content: bytes | str = error.content or b""
    return GoogleDriveHttpError(
        status_code=error.status_code,
        reasons=_error_reasons(error.error_details),
        access_denied=is_access_denied(error),
        message=str(error),
        url=error.uri,
        body=(
            content.decode(errors="replace") if isinstance(content, bytes) else content
        ),
    )


def _body_reasons(body: Any) -> tuple[str, ...]:
    """The reasons in a parsed Google error body."""
    error_body = body.get("error") if isinstance(body, dict) else None
    if not isinstance(error_body, dict):
        return ()
    return _error_reasons(error_body.get("errors")) + _error_reasons(
        error_body.get("details")
    )


def _from_requests_error(error: requests.HTTPError) -> GoogleDriveHttpError:
    response = error.response
    status = response.status_code if response is not None else 0
    reasons: tuple[str, ...] = ()
    if response is not None:
        try:
            body = response.json()
        except ValueError:
            body = None
        reasons = _body_reasons(body)
    rate_limited = status == 429 or any(
        reason in _RATE_LIMIT_REASONS for reason in reasons
    )
    return GoogleDriveHttpError(
        status_code=status,
        reasons=reasons,
        access_denied=status in (403, 404) and not rate_limited,
        message=str(error),
        method=(
            response.request.method
            if response is not None and response.request is not None
            else None
        ),
        url=response.url if response is not None else None,
        body=response.text if response is not None else None,
    )


def _translate(error: Exception) -> Exception:
    if isinstance(error, HttpError):
        return _from_http_error(error)
    if isinstance(error, RefreshError):
        return GoogleDriveRefreshError(str(error))
    if isinstance(error, requests.HTTPError):
        return _from_requests_error(error)
    return error


# A lost connection, a timeout, or a body stream that broke partway.
_TRANSIENT_REQUEST_ERRORS = (
    requests.ConnectionError,
    requests.Timeout,
    requests.exceptions.ChunkedEncodingError,
)


# A request that got no answer from Google: a token request through google-auth
# (``TransportError``), an API call through httplib2, or a raw requests call.
GOOGLE_CONNECTION_ERRORS: tuple[type[Exception], ...] = (
    TransportError,
    httplib2.ServerNotFoundError,
    requests.ConnectionError,
    requests.Timeout,
    ConnectionError,
    TimeoutError,
)


def is_google_timeout(error: BaseException) -> bool:
    """True when a connection error, or an error it wraps, is a timeout."""
    seen: set[int] = set()
    current: BaseException | None = error
    while current is not None and id(current) not in seen:
        if isinstance(current, (TimeoutError, requests.Timeout)):
            return True
        seen.add(id(current))
        current = current.__cause__ or current.__context__
    return False


def _is_transient_docs_error(error: BaseException) -> bool:
    if isinstance(error, _TRANSIENT_REQUEST_ERRORS):
        return True
    return isinstance(error, requests.HTTPError) and (
        _from_requests_error(error).transient
    )


def is_transient_google_error(error: BaseException) -> bool:
    """A gateway error worth trying again later: a rate limit, a server error,
    or a lost connection."""
    if isinstance(error, GoogleDriveHttpError):
        return error.transient
    return isinstance(error, _TRANSIENT_REQUEST_ERRORS)


# The connection errors that googleapiclient's own retry covers.
_DOWNLOAD_CONNECTION_ERRORS: tuple[type[Exception], ...] = (
    *GOOGLE_CONNECTION_ERRORS,
    ssl.SSLError,
)


def _is_transient_download_error(error: BaseException) -> bool:
    if isinstance(error, HttpError):
        return _from_http_error(error).transient
    return isinstance(error, _DOWNLOAD_CONNECTION_ERRORS)


# The only retry of a media download: the download itself does not retry, so
# the limiter sees each rate-limited try. Google's quotas refill within a
# minute, and these waits add up to more than a minute.
_retry_transient_download = retry_builder(
    tries=_DOWNLOAD_TRIES,
    delay=_DOWNLOAD_RETRY_DELAY_SECONDS,
    max_delay=_DOWNLOAD_RETRY_MAX_DELAY_SECONDS,
    exceptions=(HttpError, *_DOWNLOAD_CONNECTION_ERRORS),
    retry_if=_is_transient_download_error,
)

_retry_transient_fetch = retry_builder(
    tries=_DOCS_FETCH_TRIES,
    delay=_DOCS_FETCH_RETRY_DELAY_SECONDS,
    max_delay=_DOCS_FETCH_RETRY_MAX_DELAY_SECONDS,
    exceptions=requests.RequestException,
    retry_if=_is_transient_docs_error,
)


def _status_outcome(status: int, reasons: tuple[str, ...]) -> RequestOutcome:
    if status == 429 or any(reason in _RATE_LIMIT_REASONS for reason in reasons):
        return RequestOutcome.RATE_LIMITED
    if status >= 500:
        return RequestOutcome.SERVER_ERROR
    if status >= 400:
        return RequestOutcome.DENIED
    if status == 0:
        return RequestOutcome.NETWORK_ERROR
    return RequestOutcome.OK


def _request_outcome(error: Exception) -> RequestOutcome:
    """The outcome of a request that raised ``error``."""
    if isinstance(error, ExportSizeThresholdExceeded):
        # Google answered. The gateway stopped reading a large body.
        return RequestOutcome.OK
    translated = _translate(error)
    if isinstance(translated, GoogleDriveHttpError):
        return _status_outcome(translated.status_code, translated.reasons)
    if isinstance(translated, GoogleDriveRefreshError):
        return RequestOutcome.DENIED
    # A lost connection, a timeout, or a body stream that broke partway.
    return RequestOutcome.NETWORK_ERROR


def _record_request(api: str, outcome: RequestOutcome, count: int = 1) -> None:
    record_source_api_request(DocumentSource.GOOGLE_DRIVE.value, api, outcome, count)


class _CountingHttp:
    """Wraps the http object of a media request and counts each HTTP request.
    A media download has no ``execute``, so the gateway counts at this
    level."""

    def __init__(self, http: Any, api: str) -> None:
        self._http = http
        self._api = api

    def request(self, *args: Any, **kwargs: Any) -> Any:
        try:
            response, content = self._http.request(*args, **kwargs)
        except Exception as error:
            _record_request(self._api, _request_outcome(error))
            raise
        reasons: tuple[str, ...] = ()
        if response.status == 403:
            try:
                reasons = _body_reasons(json.loads(content))
            except ValueError:
                pass
        _record_request(self._api, _status_outcome(response.status, reasons))
        return response, content

    def __getattr__(self, name: str) -> Any:
        # Delegates every other attribute of the wrapped http object.
        return getattr(self._http, name)  # ods: ignore[getattr]


def _is_transient_drive_error(error: BaseException) -> bool:
    """A lost connection, a rate limit, or a server error."""
    if isinstance(error, HttpError):
        return _from_http_error(error).transient
    return isinstance(error, TRANSIENT_CONNECTION_ERRORS)


# For Drive calls that no other helper retries, such as a batch request.
_retry_transient_drive_call = retry_builder(
    tries=_DOCS_FETCH_TRIES,
    delay=_DOCS_FETCH_RETRY_DELAY_SECONDS,
    max_delay=_DOCS_FETCH_RETRY_MAX_DELAY_SECONDS,
    exceptions=(HttpError, *TRANSIENT_CONNECTION_ERRORS),
    retry_if=_is_transient_drive_error,
)


class _TransientBatchCalls(Exception):
    """Google refused some calls of a batch for their rate, or failed them
    with a server error. They are sent again."""


# For the single calls of a batch that Google refused for their rate. Each
# try spends from the limiter again, as a new batch of those calls.
_retry_transient_batch_calls = retry_builder(
    tries=_DOCS_FETCH_TRIES,
    delay=_DOCS_FETCH_RETRY_DELAY_SECONDS,
    max_delay=_DOCS_FETCH_RETRY_MAX_DELAY_SECONDS,
    exceptions=_TransientBatchCalls,
)


@contextmanager
def _google_errors() -> Iterator[None]:
    try:
        yield
    except (HttpError, RefreshError, requests.HTTPError) as error:
        raise _translate(error) from error


def _translated(func: Callable[_P, _R]) -> Callable[_P, _R]:
    """Raises the gateway's errors in place of the SDK's. A generator operation
    is wrapped for the whole iteration, since its calls run lazily."""
    if inspect.isgeneratorfunction(func):

        @functools.wraps(func)
        def generator(*args: Any, **kwargs: Any) -> Iterator[Any]:
            with _google_errors():
                yield from func(*args, **kwargs)

        return cast(Callable[_P, _R], generator)

    @functools.wraps(func)
    def wrapper(*args: _P.args, **kwargs: _P.kwargs) -> _R:
        with _google_errors():
            return func(*args, **kwargs)

    return wrapper


_LIMITER_ATTRIBUTE = "_source_api_limiter"


def attach_source_api_limiter(
    ops: "GoogleDriveSourceOperations", limiter: SourceApiLimiter
) -> None:
    """Makes the gateway spend from ``limiter`` before each Drive and Docs
    request. A gateway takes no extra constructor argument, so the connector
    attaches the limiter after it builds the gateway."""
    vars(ops)[_LIMITER_ATTRIBUTE] = limiter


_TOKEN_SOURCE_ATTRIBUTE = "_integration_token_source"


def attach_integration_token_source(
    ops: "GoogleDriveSourceOperations", token_source: "IntegrationTokenSource"
) -> None:
    """Makes the gateway act as the user of a personal index token source, in
    place of the credential of its credentials provider. The gateway then
    has an OAuth credential: it never impersonates, and its Drive calls see
    only what the user can see. A gateway takes no extra constructor
    argument, so the connector attaches the source after it builds the
    gateway, before the first call."""
    vars(ops)[_TOKEN_SOURCE_ATTRIBUTE] = token_source


def reads_as_token_user(ops: "GoogleDriveSourceOperations") -> bool:
    """Whether the gateway acts as the user of a personal index token. Its
    reads must then give the same content to every reader of a file, since
    users share one indexed copy."""
    return _TOKEN_SOURCE_ATTRIBUTE in vars(ops)


def _docs_get_params(token_user: bool) -> dict[str, str]:
    """The documents.get parameters. Without suggestionsViewMode, Docs shows
    suggested edits inline to an editor and hides them from a viewer. A
    personal index copy is shared by every reader, so a token user reads
    the document with no suggestions. Comments are left out by default."""
    params = {"includeTabsContent": "true"}
    if token_user:
        params["suggestionsViewMode"] = "PREVIEW_WITHOUT_SUGGESTIONS"
    return params


# about.get answers in well under a second; a stalled socket must not hold
# the indexing thread.
_TOKEN_USER_EMAIL_TIMEOUT_SECONDS = 30.0


def _token_user_email(creds: OAuthCredentials) -> str:
    """The email of the user who granted the token (Drive about.get). A token
    that Google refuses raises CredentialExpiredError."""
    drive: Any = build_google_service(
        GoogleService.DRIVE,
        creds,
        timeout_seconds=_TOKEN_USER_EMAIL_TIMEOUT_SECONDS,
    )
    request = drive.about().get(fields=_ABOUT_USER_FIELDS)
    try:
        about = _retry_transient_drive_call(
            _LimitedRequest(request, None, DriveQuotaApi.DRIVE.value).execute
        )()
    except HttpError as error:
        if error.resp.status == 401:
            raise CredentialExpiredError(
                "Google refused the user's access token (401)."
            ) from error
        raise
    except RefreshError as error:
        raise CredentialExpiredError(
            f"Google refused the user's access token: {error}"
        ) from error
    email = (about.get("user") or {}).get("emailAddress")
    if not email:
        raise CredentialExpiredError("Google returned no email for the access token.")
    return email


def _is_user_rate_limit(error: GoogleDriveHttpError) -> bool:
    """Whether Google limited the user, and not the whole project.

    Drive names a per-user limit with the reason userRateLimitExceeded. The
    Docs API, and sometimes Drive, answer 429 with a general reason and name
    the quota in the error's metadata: a per-user quota has a limit name
    that ends in PerUser, for example ReadRequestsPerMinutePerUser."""
    if "userRateLimitExceeded" in error.reasons:
        return True
    return any("peruser" in name.lower() for name in _quota_limit_names(error.body))


def _quota_limit_names(body: str | None) -> list[str]:
    """The `quota_limit` values in the details of a Google error body."""
    if not body:
        return []
    try:
        parsed = json.loads(body)
    except ValueError:
        return []
    error = parsed.get("error") if isinstance(parsed, dict) else None
    details = error.get("details") if isinstance(error, dict) else None
    names: list[str] = []
    for detail in details if isinstance(details, list) else []:
        metadata = detail.get("metadata") if isinstance(detail, dict) else None
        if isinstance(metadata, dict) and isinstance(metadata.get("quota_limit"), str):
            names.append(metadata["quota_limit"])
    return names


class _LimitedRequest:
    """A googleapiclient request that counts each ``execute`` by its outcome.
    With a limiter, it also spends before each ``execute`` and reports a
    rate-limit answer. The retry helpers call ``execute`` again for each try,
    so each try counts, spends and reports.

    ``answers_counted`` is for a batch: its callback counts the answer of each
    request in it, so a batch that Google answers is not counted here. A
    batch that gets no answer is one HTTP request, so it counts as one
    network error."""

    def __init__(
        self,
        request: Any,
        limiter: SourceApiLimiter | None,
        api: str,
        units: int = 0,
        user_email: str | None = None,
        request_count: int = 1,
        answers_counted: bool = False,
    ) -> None:
        self._request = request
        self._limiter = limiter
        self._api = api
        self._units = units
        self._user_email = user_email
        self._request_count = request_count
        self._answers_counted = answers_counted

    def execute(self) -> Any:
        if self._limiter is not None:
            self._limiter.acquire(
                self._api, self._units, self._user_email, self._request_count
            )
        try:
            result = self._request.execute()
        except Exception as error:
            outcome = _request_outcome(error)
            _record_request(
                self._api,
                outcome,
                (1 if outcome == RequestOutcome.NETWORK_ERROR else self._request_count),
            )
            if self._limiter is not None and isinstance(error, HttpError):
                translated = _from_http_error(error)
                if translated.rate_limited:
                    self._limiter.report_rate_limit(
                        self._api,
                        self._user_email,
                        _is_user_rate_limit(translated),
                        self._request_count,
                    )
            raise
        if not self._answers_counted:
            _record_request(self._api, RequestOutcome.OK, self._request_count)
        return result


def _add_resource_key_header(
    request: Any, file_id: str, resource_key: str | None
) -> None:
    if resource_key:
        request.headers[DRIVE_RESOURCE_KEY_HEADER] = f"{file_id}/{resource_key}"


def _download(request: Any, file_id: str, size_threshold: int) -> bytes:
    # A retry of the download passes the same request again.
    if not isinstance(request.http, _CountingHttp):
        request.http = _CountingHttp(request.http, DriveQuotaApi.DRIVE.value)
    response_bytes = io.BytesIO()
    downloader = MediaIoBaseDownload(
        response_bytes, request, chunksize=size_threshold + _CHUNK_SIZE_BUFFER
    )
    done = False
    while not done:
        # No num_retries: _retry_transient_download retries the whole call,
        # so the limiter sees a rate-limited try.
        download_progress, done = downloader.next_chunk()
        if download_progress.resumable_progress > size_threshold:
            raise ExportSizeThresholdExceeded(
                f"File {file_id} exceeds size threshold of {size_threshold}"
            )

    response = response_bytes.getvalue()
    if not response:
        logger.warning("Failed to download %s", file_id)
        return bytes()
    return response


_ALL_CAPABILITIES = frozenset(CredentialCapability)
_PERM_SYNC_CAPABILITIES = frozenset(
    {
        CredentialCapability.DOC_PERMISSION_SYNC,
        CredentialCapability.EXTERNAL_GROUP_SYNC,
    }
)
_DEGRADES_ON_DENIAL = (
    "Hierarchy and shortcut reads treat a denial as a missing item, so a probe "
    "cannot fail on permissions."
)


def _serialize_refresh(
    creds: ServiceAccountCredentials | OAuthCredentials,
) -> ServiceAccountCredentials | OAuthCredentials:
    """Lets one thread at a time refresh a credential that threads share. A
    thread that waited skips its refresh when the token changed meanwhile.
    The check compares tokens, not ``valid``, so a forced refresh after a 401
    still runs."""
    if "_onyx_refresh_lock" in vars(creds):
        return creds
    lock = threading.Lock()
    unlocked_refresh = creds.refresh

    def refresh(request: GoogleAuthRequest) -> None:
        token_before = creds.token
        with lock:
            if creds.token == token_before:
                unlocked_refresh(request)

    vars(creds)["refresh"] = refresh
    vars(creds)["_onyx_refresh_lock"] = lock
    return creds


class _ClientKind(str, Enum):
    DRIVE = "drive"
    DIRECTORY = "directory"
    DOCS = "docs"
    DRIVE_ACCESS_CHECK = "drive_access_check"


class GoogleDriveSourceOperations(SourceOperations):
    source = DocumentSource.GOOGLE_DRIVE
    sdk_modules = ("google", "googleapiclient")
    # The gateway reads only the credential.
    config_keys = frozenset()

    _cached_auth: GoogleDriveAuth | None = None
    _cached_creds: ServiceAccountCredentials | OAuthCredentials | None = None

    def _auth_lock(self) -> threading.Lock:
        """Guards the first credential load, which refreshes the token.
        ``dict.setdefault`` is atomic under the GIL, so no guard lock is
        needed."""
        return vars(self).setdefault("_auth_lock_instance", threading.Lock())

    def _token_source(self) -> "IntegrationTokenSource | None":
        return vars(self).get(_TOKEN_SOURCE_ATTRIBUTE)

    def _load_token_creds__locked(
        self, token_source: "IntegrationTokenSource"
    ) -> OAuthCredentials:
        """Call under ``_auth_lock``."""
        if self._cached_creds is None:
            self._cached_creds = get_integration_token_creds(token_source)
        if not isinstance(self._cached_creds, OAuthCredentials):
            raise RuntimeError("Bug: a token source gateway has no OAuth credential.")
        return self._cached_creds

    def _load_auth(self) -> None:
        with self._auth_lock():
            if self._cached_auth is not None:
                return
            token_source = self._token_source()
            if token_source is not None:
                creds = self._load_token_creds__locked(token_source)
                self._cached_auth = GoogleDriveAuth(
                    kind=GoogleCredentialKind.OAUTH,
                    primary_admin_email=_token_user_email(creds),
                )
                return
            with self.credentials_provider:
                credentials = self.credentials_provider.get_credentials()
                primary_admin_email = credentials.get(DB_CREDENTIALS_PRIMARY_ADMIN_KEY)
                if not primary_admin_email:
                    raise ConnectorMissingCredentialError(
                        "Google Drive (no primary admin email in the credential)"
                    )
                creds, refreshed = get_google_creds(
                    credentials=credentials, source=DocumentSource.GOOGLE_DRIVE
                )
                if refreshed is not None:
                    self.credentials_provider.set_credentials(refreshed)
            self._cached_creds = creds
            self._cached_auth = GoogleDriveAuth(
                kind=(
                    GoogleCredentialKind.SERVICE_ACCOUNT
                    if isinstance(creds, ServiceAccountCredentials)
                    else GoogleCredentialKind.OAUTH
                ),
                primary_admin_email=primary_admin_email,
                refreshed_credential_json=refreshed,
            )

    def _auth(self) -> GoogleDriveAuth:
        if self._cached_auth is None:
            self._load_auth()
        if self._cached_auth is None:
            raise RuntimeError("Bug: the credential load set no auth.")
        return self._cached_auth

    def _creds(self) -> ServiceAccountCredentials | OAuthCredentials:
        if self._cached_creds is None:
            token_source = self._token_source()
            if token_source is None:
                self._load_auth()
            else:
                # The user's email is not needed to call Drive as the user,
                # so a re-check makes no about.get call.
                with self._auth_lock():
                    self._load_token_creds__locked(token_source)
        if self._cached_creds is None:
            raise RuntimeError("Bug: the credential load set no credentials.")
        return self._cached_creds

    def _impersonated(
        self, user_email: str
    ) -> ServiceAccountCredentials | OAuthCredentials:
        """One credential per user, shared by every thread's clients, so each
        user's token is fetched once and refreshed when it expires."""
        by_email: dict[str, ServiceAccountCredentials | OAuthCredentials] = vars(
            self
        ).setdefault("_impersonated_by_email", {})
        creds = by_email.get(user_email)
        if creds is not None:
            return creds
        lock: threading.Lock = vars(self).setdefault(
            "_impersonation_lock", threading.Lock()
        )
        with lock:
            creds = by_email.get(user_email)
            if creds is None:
                creds = _serialize_refresh(
                    get_impersonated_creds(self._creds(), user_email)
                )
                by_email[user_email] = creds
        return creds

    def _thread_clients(self, kind: _ClientKind) -> OrderedDict[str, Any]:
        """This thread's clients of one kind by user, least recently used
        first. A client is not thread-safe."""
        local: threading.local = vars(self).setdefault(
            "_thread_local_clients", threading.local()
        )
        return vars(local).setdefault(kind.value, OrderedDict())

    def _thread_client(
        self,
        kind: _ClientKind,
        user_email: str,
        build_client: Callable[[], Any],
        max_clients: int,
    ) -> Any:
        """This thread's client for the user. Reusing it keeps the connection
        open between calls. A thread keeps only its most recent clients, so a
        run over many users does not hold one for each of them. Get the client
        again for each request: a generator can resume on another thread, and
        this thread can close the client meanwhile."""
        clients = self._thread_clients(kind)
        client = clients.get(user_email)
        if client is not None:
            clients.move_to_end(user_email)
            return client
        client = build_client()
        clients[user_email] = client
        if len(clients) > max_clients:
            _, oldest = clients.popitem(last=False)
            oldest.close()
        return client

    def _drive(self, user_email: str) -> Any:
        return self._thread_client(
            _ClientKind.DRIVE,
            user_email,
            lambda: build_google_service(
                GoogleService.DRIVE, self._impersonated(user_email)
            ),
            max_clients=_MAX_DRIVE_CLIENTS_PER_THREAD,
        )

    def _drop_drive_client(self, user_email: str) -> None:
        """Drops this thread's Drive client for the user. The next call builds
        a new one, with new connections: a socket that broke stays in the old
        client's connection pool."""
        self._thread_clients(_ClientKind.DRIVE).pop(user_email, None)

    def _execute_drive(
        self,
        user_email: str,
        build_request: Callable[[Any], Any],
        units: int,
        request_count: int = 1,
        answers_counted: bool = False,
    ) -> Any:
        """Builds a request from the user's Drive client and executes it. A
        lost connection, a rate limit or a server error is tried again with
        backoff. After a lost connection, the next try uses a new client.
        ``request_count`` is the number of calls in a batch. Each try spends
        and reports its rate-limit answer: the limiter cuts on the refused
        share, not on one answer."""

        def execute_once() -> Any:
            try:
                return self._limited(
                    build_request(self._drive(user_email)),
                    units,
                    user_email,
                    request_count,
                    answers_counted,
                ).execute()
            except TRANSIENT_CONNECTION_ERRORS:
                self._drop_drive_client(user_email)
                raise

        return _retry_transient_drive_call(execute_once)()

    def _directory(self) -> Any:
        """The Admin SDK directory service, acting as the primary admin."""
        admin = self._auth().primary_admin_email
        return self._thread_client(
            _ClientKind.DIRECTORY,
            admin,
            lambda: build_google_service(
                GoogleService.ADMIN, self._impersonated(admin)
            ),
            max_clients=1,
        )

    def _docs_session(self, user_email: str) -> AuthorizedSession:
        """This thread's Docs API session for the user."""
        return self._thread_client(
            _ClientKind.DOCS,
            user_email,
            lambda: AuthorizedSession(self._impersonated(user_email)),
            max_clients=_MAX_DOCS_SESSIONS_PER_THREAD,
        )

    def _limiter(self) -> SourceApiLimiter | None:
        return vars(self).get(_LIMITER_ATTRIBUTE)

    def _limited(
        self,
        request: Any,
        units: int,
        user_email: str,
        request_count: int = 1,
        answers_counted: bool = False,
    ) -> _LimitedRequest:
        """A Drive request that is counted, and spends Drive quota units when
        a limiter is attached. ``request_count`` is the number of calls in a
        batch."""
        return _LimitedRequest(
            request,
            self._limiter(),
            DriveQuotaApi.DRIVE.value,
            units,
            self._quota_user(user_email),
            request_count,
            answers_counted,
        )

    def _limited_list(
        self, list_function: Callable[[Any], Callable[..., Any]], user_email: str
    ) -> Callable[..., Any]:
        """The list function that ``list_function`` picks from the user's Drive
        client. Every page is counted, spends, and uses the client of the
        thread that reads it."""

        def limited(**kwargs: Any) -> Any:
            request = list_function(self._drive(user_email))(**kwargs)
            return self._limited(request, DRIVE_LIST_UNITS, user_email)

        return limited

    def _counted_list(
        self, list_function: Callable[[Any], Callable[..., Any]]
    ) -> Callable[..., Any]:
        """The list function that ``list_function`` picks from the directory
        client. Every page is counted, and uses the client of the thread that
        reads it."""

        def counted(**kwargs: Any) -> Any:
            request = list_function(self._directory())(**kwargs)
            return _LimitedRequest(request, None, _ADMIN_API)

        return counted

    def _limited_download(
        self,
        request: Any,
        file_id: str,
        size_threshold: int,
        user_email: str,
        report_rate_limit: Callable[[Exception], None],
    ) -> bytes:
        self._spend(DriveQuotaApi.DRIVE, DRIVE_CONTENT_UNITS, user_email, bulk=True)
        try:
            return _download(request, file_id, size_threshold)
        except HttpError as error:
            report_rate_limit(error)
            raise

    def _quota_user(self, user_email: str) -> str:
        """The user whose quota a call spends. A service account acts as the
        user it impersonates. An OAuth credential always acts as the user who
        granted it, whatever user the caller names. Only a limiter reads it."""
        if self._limiter() is None:
            return user_email
        auth = self._auth()
        if auth.kind == GoogleCredentialKind.SERVICE_ACCOUNT:
            return user_email
        return auth.primary_admin_email

    def _spend(
        self, api: DriveQuotaApi, units: int, user_email: str, *, bulk: bool = False
    ) -> None:
        """For a call that is not a plain request, such as a media download.
        A content read is ``bulk``: it waits after listing and sync calls."""
        limiter = self._limiter()
        if limiter is not None:
            limiter.acquire(api.value, units, self._quota_user(user_email), bulk=bulk)

    def _report_rate_limit(
        self, api: DriveQuotaApi, user_email: str, error: Exception
    ) -> None:
        """Reports one try that Google refused for its rate. Each refused try
        reports: the limiter cuts on the refused share, not on one answer."""
        self._report_rate_limits(api, user_email, [error])

    def _report_rate_limits(
        self, api: DriveQuotaApi, user_email: str, errors: list[Exception]
    ) -> None:
        """Reports the rate-limit answers among ``errors``, one report for
        each scope with its count."""
        limiter = self._limiter()
        if limiter is None:
            return
        by_scope = {True: 0, False: 0}
        for error in errors:
            translated = _translate(error)
            if isinstance(translated, GoogleDriveHttpError) and translated.rate_limited:
                by_scope[_is_user_rate_limit(translated)] += 1
        for user_scope, count in by_scope.items():
            if count:
                limiter.report_rate_limit(
                    api.value, self._quota_user(user_email), user_scope, count
                )

    def _reporter(
        self, api: DriveQuotaApi, user_email: str
    ) -> Callable[[Exception], None]:
        """A reporter for each try of one call."""
        return functools.partial(self._report_rate_limit, api, user_email)

    def _domain(self) -> str:
        return self._auth().primary_admin_email.split("@")[-1]

    @source_operation(
        capabilities=_ALL_CAPABILITIES,
        consumes=OperationConsumes.CREDENTIAL,
    )
    @_translated
    def authenticate(self) -> GoogleDriveAuth:
        """Loads the credential, refreshing its token. Runs once per gateway; a
        refreshed OAuth token is written back through the credentials
        provider."""
        return self._auth()

    @source_operation(
        capabilities={CredentialCapability.INDEXING},
        consumes=OperationConsumes.CREDENTIAL,
    )
    @_translated
    def get_root_folder_id(self, *, user_email: str) -> str:
        """The id of the user's My Drive root. Fails when the user cannot be
        impersonated or has no Drive access."""
        return self._execute_drive(
            user_email,
            lambda drive: drive.files().get(
                fileId="root", fields=GoogleFields.ID.value
            ),
            DRIVE_READ_UNITS,
        )[GoogleFields.ID.value]

    @source_operation(
        capabilities={CredentialCapability.INDEXING},
        consumes=OperationConsumes.CREDENTIAL,
        variants=tuple(DriveCorpus),
    )
    @_translated
    def list_files(
        self,
        *,
        variant: DriveCorpus,
        user_email: str,
        fields: str,
        query: str | None = None,
        drive_id: str | None = None,
        order_by: str | None = None,
        page_token: str | None = None,
        page_size: int | None = None,
        max_num_pages: int | None = None,
        continue_on_404_or_403: bool = False,
    ) -> Iterator[GoogleDriveFileType | str]:
        """files.list over a corpus. ``fields`` must request nextPageToken.
        With ``max_num_pages``, yields the next page token (a str) after that
        many pages and stops; without it, yields files only."""
        if (variant == DriveCorpus.DRIVE) != (drive_id is not None):
            raise ValueError("A drive listing needs drive_id, and only it.")
        kwargs: dict[str, Any] = {"corpora": variant.value, "fields": fields}
        if query is not None:
            kwargs["q"] = query
        if variant != DriveCorpus.USER:
            kwargs["supportsAllDrives"] = True
            kwargs["includeItemsFromAllDrives"] = True
        if drive_id is not None:
            kwargs["driveId"] = drive_id
        if order_by is not None:
            kwargs["orderBy"] = order_by
        if page_token:
            kwargs["pageToken"] = page_token
        if page_size is not None:
            kwargs["pageSize"] = page_size
        retrieval_function = self._limited_list(
            lambda drive: drive.files().list, user_email
        )
        if max_num_pages is None:
            yield from execute_paginated_retrieval(
                retrieval_function=retrieval_function,
                list_key="files",
                continue_on_404_or_403=continue_on_404_or_403,
                **kwargs,
            )
            return
        yield from execute_paginated_retrieval_with_max_pages(
            retrieval_function=retrieval_function,
            max_num_pages=max_num_pages,
            list_key="files",
            continue_on_404_or_403=continue_on_404_or_403,
            **kwargs,
        )

    @source_operation(
        capabilities={CredentialCapability.INDEXING},
        consumes=OperationConsumes.CREDENTIAL,
        untested=_DEGRADES_ON_DENIAL,
    )
    @_translated
    def get_file(
        self,
        *,
        user_email: str,
        file_id: str,
        fields: str,
        resource_key: str | None = None,
    ) -> GoogleDriveFileType | None:
        """files.get, or None when the user cannot see the file (403, 404, or a
        failed impersonation). A rate limit raises."""

        def build_request(drive: Any) -> Any:
            request = drive.files().get(
                fileId=file_id, fields=fields, supportsAllDrives=True
            )
            _add_resource_key_header(request, file_id, resource_key)
            return request

        try:
            file = self._execute_drive(user_email, build_request, DRIVE_READ_UNITS)
        except HttpError as e:
            # A 403 rate limit that outlasted the retries is no denial.
            if is_access_denied(e):
                logger.debug("Cannot access Drive file %s: %s", file_id, e)
                return None
            raise
        except RefreshError:
            logger.debug("Cannot access Drive file %s: impersonation failed", file_id)
            return None
        if resource_key:
            file[DRIVE_RESOURCE_KEY_FIELD] = resource_key
        return file

    @source_operation(
        capabilities={CredentialCapability.INDEXING},
        consumes=OperationConsumes.CREDENTIAL,
        untested=(
            "Exercised only by the configured shared drive and folder checks; "
            "the coverage spy has an empty config."
        ),
    )
    @_translated
    def probe_target(
        self, *, user_email: str, target_id: str
    ) -> GoogleDriveFileType | None:
        """Metadata of a requested drive or folder, or None if this user cannot
        see it. Rate limits and server errors are retried, then raise: reading
        them as "cannot see it" would pick a weaker principal."""
        try:
            request = (
                self._drive(user_email)
                .files()
                .get(
                    fileId=target_id,
                    supportsAllDrives=True,
                    fields=_TARGET_PROBE_FIELDS,
                )
            )
            return execute_access_probe(
                self._limited(request, DRIVE_READ_UNITS, user_email)
            )
        except RefreshError:
            return None

    @source_operation(
        capabilities={CredentialCapability.INDEXING},
        consumes=OperationConsumes.CREDENTIAL,
        untested=(
            "Used only to re-index documents that failed; a probe would need "
            "failed document ids."
        ),
    )
    @_translated
    def batch_get_files(
        self, *, user_email: str, file_ids_by_key: dict[str, str], fields: str
    ) -> DriveBatchResult:
        """files.get for many files in batch requests, keyed by the caller's
        key. Per-file errors go to ``errors``. A call that Google refused for
        its rate, or failed with a server error, is sent again with backoff,
        so only a denial or a refusal that outlasts the retries is an
        error."""
        result = DriveBatchResult()
        keys = list(file_ids_by_key)
        for start in range(0, len(keys), _MAX_BATCH_SIZE):
            files, errors = self._batch_get_chunk_with_retries(
                user_email,
                {
                    key: file_ids_by_key[key]
                    for key in keys[start : start + _MAX_BATCH_SIZE]
                },
                fields,
            )
            result.files.update(files)
            for request_id, exception in errors.items():
                logger.warning("Error retrieving file %s: %s", request_id, exception)
                result.errors[request_id] = _translate(exception)
        return result

    def _batch_get_chunk_with_retries(
        self, user_email: str, file_ids_by_key: dict[str, str], fields: str
    ) -> tuple[dict[str, GoogleDriveFileType], dict[str, Exception]]:
        """One chunk of files.get calls. The calls that got a rate limit or a
        server error go again in a new batch, with backoff. After the last
        try, their errors stay."""
        files: dict[str, GoogleDriveFileType] = {}
        errors: dict[str, Exception] = {}
        pending = dict(file_ids_by_key)

        def read_pending() -> None:
            read, failed = self._batch_get_chunk(user_email, pending, fields)
            files.update(read)
            for key in read:
                pending.pop(key)
                errors.pop(key, None)
            errors.update(failed)
            transient = {
                key for key, error in failed.items() if _is_transient_drive_error(error)
            }
            for key in list(pending):
                if key not in transient:
                    pending.pop(key)
            if pending:
                raise _TransientBatchCalls(
                    f"{len(pending)} of the batch's files.get calls failed for "
                    "the rate or with a server error"
                )

        try:
            _retry_transient_batch_calls(read_pending)()
        except _TransientBatchCalls:
            pass
        return files, errors

    def _batch_get_chunk(
        self, user_email: str, file_ids_by_key: dict[str, str], fields: str
    ) -> tuple[dict[str, GoogleDriveFileType], dict[str, Exception]]:
        """One batch request of at most _MAX_BATCH_SIZE files.get calls. A try
        that fails as a whole is sent again, so each try starts empty."""
        files: dict[str, GoogleDriveFileType] = {}
        errors: dict[str, Exception] = {}

        def callback(
            request_id: str,
            response: GoogleDriveFileType,
            exception: Exception | None,
        ) -> None:
            if exception is not None:
                _record_request(DriveQuotaApi.DRIVE.value, _request_outcome(exception))
                errors[request_id] = exception
            else:
                _record_request(DriveQuotaApi.DRIVE.value, RequestOutcome.OK)
                files[request_id] = response

        def build_batch(service: Any) -> BatchHttpRequest:
            files.clear()
            errors.clear()
            batch = cast(
                BatchHttpRequest, service.new_batch_http_request(callback=callback)
            )
            for key, file_id in file_ids_by_key.items():
                batch.add(
                    service.files().get(
                        fileId=file_id, supportsAllDrives=True, fields=fields
                    ),
                    request_id=key,
                )
            return batch

        # A batch counts as one read for each file in it.
        self._execute_drive(
            user_email,
            build_batch,
            DRIVE_READ_UNITS * len(file_ids_by_key),
            request_count=len(file_ids_by_key),
            answers_counted=True,
        )
        # Google can refuse single calls of a batch for their rate. Report
        # them by scope, with their count.
        self._report_rate_limits(DriveQuotaApi.DRIVE, user_email, list(errors.values()))
        return files, errors

    @source_operation(
        capabilities={CredentialCapability.INDEXING},
        consumes=OperationConsumes.CREDENTIAL,
        untested=(
            "Called only by the personal index re-check, which runs on a "
            "user's token and has no capability check."
        ),
    )
    @_translated
    def check_files_access(
        self, *, file_ids: Sequence[str], timeout_seconds: float
    ) -> DriveBatchResult:
        """files.get (id and trashed) for at most _MAX_BATCH_SIZE files in one
        batch request, as the user of an OAuth credential. For the personal
        index re-check: one try with no retry and no limiter wait, and each
        socket operation waits at most ``timeout_seconds``. Keyed by file
        id; per-file errors go to ``errors``. A batch that fails as a whole
        raises."""
        unique_ids = list(dict.fromkeys(file_ids))
        if len(unique_ids) > _MAX_BATCH_SIZE:
            raise ValueError(
                f"At most {_MAX_BATCH_SIZE} files in one access check, got "
                f"{len(unique_ids)}."
            )
        result = DriveBatchResult()
        if not unique_ids:
            return result
        creds = self._creds()
        if not isinstance(creds, OAuthCredentials):
            # A service account acting as itself would answer for the
            # service account, not for a user.
            raise ValueError("The access check runs only on a user's OAuth token.")

        def callback(
            request_id: str,
            response: GoogleDriveFileType,
            exception: Exception | None,
        ) -> None:
            if exception is not None:
                _record_request(DriveQuotaApi.DRIVE.value, _request_outcome(exception))
                result.errors[request_id] = _translate(exception)
            else:
                _record_request(DriveQuotaApi.DRIVE.value, RequestOutcome.OK)
                result.files[request_id] = response

        service = self._access_check_drive(creds, timeout_seconds)
        batch = cast(
            BatchHttpRequest, service.new_batch_http_request(callback=callback)
        )
        for file_id in unique_ids:
            batch.add(
                service.files().get(
                    fileId=file_id,
                    supportsAllDrives=True,
                    fields=_ACCESS_CHECK_FIELDS,
                ),
                request_id=file_id,
            )
        try:
            # No limiter: the re-check has its own time budget and must not
            # wait behind an indexing backoff.
            _LimitedRequest(
                batch,
                None,
                DriveQuotaApi.DRIVE.value,
                request_count=len(unique_ids),
                answers_counted=True,
            ).execute()
        except TRANSIENT_CONNECTION_ERRORS:
            # A socket that broke stays in the client's connection pool.
            self._thread_clients(_ClientKind.DRIVE_ACCESS_CHECK).pop(
                str(timeout_seconds), None
            )
            raise
        return result

    def _access_check_drive(
        self, creds: OAuthCredentials, timeout_seconds: float
    ) -> Any:
        """This thread's short-timeout Drive client for the access check."""
        return self._thread_client(
            _ClientKind.DRIVE_ACCESS_CHECK,
            str(timeout_seconds),
            lambda: build_google_service(
                GoogleService.DRIVE,
                _serialize_refresh(creds),
                timeout_seconds=timeout_seconds,
            ),
            max_clients=1,
        )

    @source_operation(
        capabilities={
            CredentialCapability.INDEXING,
            CredentialCapability.EXTERNAL_GROUP_SYNC,
        },
        consumes=OperationConsumes.CREDENTIAL,
    )
    @_translated
    def list_drives(
        self, *, user_email: str, use_domain_admin_access: bool
    ) -> Iterator[str]:
        """Ids of the shared drives the user can see. With domain admin access,
        every shared drive of the domain."""
        for drive in execute_paginated_retrieval(
            retrieval_function=self._limited_list(
                lambda drive: drive.drives().list, user_email
            ),
            list_key="drives",
            useDomainAdminAccess=use_domain_admin_access,
            fields="drives(id),nextPageToken",
        ):
            yield drive["id"]

    @source_operation(
        capabilities={CredentialCapability.INDEXING},
        consumes=OperationConsumes.CREDENTIAL,
    )
    @_translated
    def list_named_drives(
        self, *, user_email: str, use_domain_admin_access: bool
    ) -> Iterator[GoogleSharedDrive]:
        """The shared drives ``list_drives`` lists, with their names."""
        for drive in execute_paginated_retrieval(
            retrieval_function=self._limited_list(
                lambda drive: drive.drives().list, user_email
            ),
            list_key="drives",
            useDomainAdminAccess=use_domain_admin_access,
            fields="drives(id, name),nextPageToken",
        ):
            yield GoogleSharedDrive(id=drive["id"], name=drive.get("name") or "")

    @source_operation(
        capabilities={CredentialCapability.INDEXING},
        consumes=OperationConsumes.CREDENTIAL,
        untested=_DEGRADES_ON_DENIAL,
    )
    @_translated
    def get_shared_drive_name(self, *, user_email: str, drive_id: str) -> str | None:
        """The name of a shared drive (files.get calls every drive root
        'Drive'), or None when the user cannot see the drive."""
        try:
            drive = self._execute_drive(
                user_email,
                lambda drive: drive.drives().get(driveId=drive_id, fields="name"),
                DRIVE_READ_UNITS,
            )
        except HttpError as e:
            # A 403 rate limit that outlasted the retries is no denial.
            if is_access_denied(e):
                logger.debug("Cannot access drive %s: %s", drive_id, e)
                return None
            raise
        except RefreshError:
            logger.debug("Cannot access drive %s: impersonation failed", drive_id)
            return None
        return drive.get("name")

    @source_operation(
        capabilities={CredentialCapability.INDEXING},
        consumes=OperationConsumes.CREDENTIAL,
    )
    @_translated
    def can_list_drive(self, *, user_email: str, drive_id: str) -> bool:
        """Whether the user is a member who can list the shared drive.

        drives.get comes first: for a non-member, files.list can succeed with
        zero items, which would make the drive look empty rather than out of
        reach. Only access denial or a failed impersonation returns False; any
        other error raises, so the run fails instead of picking a weaker
        principal.
        """
        service = self._drive(user_email)
        try:
            drive = execute_access_probe(
                self._limited(
                    service.drives().get(driveId=drive_id, fields="id"),
                    DRIVE_READ_UNITS,
                    user_email,
                )
            )
            if drive is None:
                return False
            listing = execute_access_probe(
                self._limited(
                    service.files().list(
                        corpora="drive",
                        driveId=drive_id,
                        includeItemsFromAllDrives=True,
                        supportsAllDrives=True,
                        pageSize=1,
                        fields="files(id)",
                    ),
                    DRIVE_LIST_UNITS,
                    user_email,
                )
            )
        except RefreshError as error:
            logger.info(
                "Cannot impersonate a candidate for drive %s: %s", drive_id, error
            )
            return False
        return listing is not None

    @source_operation(
        capabilities={
            CredentialCapability.INDEXING,
            CredentialCapability.EXTERNAL_GROUP_SYNC,
        },
        consumes=OperationConsumes.CREDENTIAL,
    )
    @_translated
    def list_drive_members(
        self, *, drive_id: str, use_domain_admin_access: bool
    ) -> Iterator[dict[str, Any]]:
        """The permissions of a shared drive (its members), read as the
        primary admin. With domain admin access this works for drives the admin
        is not a member of; it answers 404 for a drive of another domain."""
        yield from execute_paginated_retrieval(
            retrieval_function=self._limited_list(
                lambda drive: drive.permissions().list,
                self._auth().primary_admin_email,
            ),
            list_key="permissions",
            fileId=drive_id,
            useDomainAdminAccess=use_domain_admin_access,
            supportsAllDrives=True,
            fields=_DRIVE_MEMBER_FIELDS,
        )

    @source_operation(
        capabilities=_PERM_SYNC_CAPABILITIES,
        consumes=OperationConsumes.CREDENTIAL,
    )
    @_translated
    def list_file_permissions(
        self, *, user_email: str, file_id: str, fields: str
    ) -> Iterator[dict[str, Any]]:
        """The permissions of a file or folder, read as a user who can see it.
        ``fields`` must request nextPageToken. Indexing also reads the
        permissions of a requested folder to pick who crawls it, but falls
        back to every user when it cannot, so only permission sync needs
        this."""
        yield from execute_paginated_retrieval(
            retrieval_function=self._limited_list(
                lambda drive: drive.permissions().list, user_email
            ),
            list_key="permissions",
            fileId=file_id,
            supportsAllDrives=True,
            fields=fields,
        )

    @source_operation(
        capabilities={CredentialCapability.INDEXING},
        consumes=OperationConsumes.CREDENTIAL,
    )
    @_translated
    def download_file(
        self,
        *,
        user_email: str,
        file_id: str,
        size_threshold: int,
        resource_key: str | None = None,
    ) -> bytes:
        """The content of an uploaded file. Raises
        ``ExportSizeThresholdExceeded`` past ``size_threshold`` bytes."""
        request = self._drive(user_email).files().get_media(fileId=file_id)
        _add_resource_key_header(request, file_id, resource_key)
        return _retry_transient_download(self._limited_download)(
            request,
            file_id,
            size_threshold,
            user_email,
            self._reporter(DriveQuotaApi.DRIVE, user_email),
        )

    @source_operation(
        capabilities={CredentialCapability.INDEXING},
        consumes=OperationConsumes.CREDENTIAL,
    )
    @_translated
    def export_file(
        self,
        *,
        user_email: str,
        file_id: str,
        mime_type: str,
        size_threshold: int,
        resource_key: str | None = None,
    ) -> bytes:
        """A Google Doc, Sheet or Slides file exported as ``mime_type``. Raises
        ``ExportSizeThresholdExceeded`` past ``size_threshold`` bytes."""
        request = (
            self._drive(user_email)
            .files()
            .export_media(fileId=file_id, mimeType=mime_type)
        )
        _add_resource_key_header(request, file_id, resource_key)
        return _retry_transient_download(self._limited_download)(
            request,
            file_id,
            size_threshold,
            user_email,
            self._reporter(DriveQuotaApi.DRIVE, user_email),
        )

    @source_operation(
        capabilities={CredentialCapability.INDEXING},
        consumes=OperationConsumes.CREDENTIAL,
    )
    @_translated
    def fetch_google_doc(
        self, *, user_email: str, doc_id: str, max_response_bytes: int
    ) -> dict[str, Any] | None:
        """A Google Doc from the Docs API, with the content of every tab. None
        when the response exceeds ``max_response_bytes``; it is streamed, so an
        oversized one is never held whole. A rate limit or a server error is
        retried with backoff; the last one raises."""
        return _retry_transient_fetch(self._fetch_google_doc_once)(
            user_email=user_email,
            doc_id=doc_id,
            max_response_bytes=max_response_bytes,
            report_rate_limit=self._reporter(DriveQuotaApi.DOCS, user_email),
        )

    @source_operation(
        capabilities={CredentialCapability.INDEXING},
        consumes=OperationConsumes.CREDENTIAL,
        untested=(
            "Needs a Google Form to read. With the Forms API off, indexing "
            "skips each Form and indexes the other files."
        ),
    )
    @_translated
    def fetch_google_form(
        self, *, user_email: str, form_id: str, max_response_bytes: int
    ) -> dict[str, Any] | None:
        """A Google Form from the Forms API: its title, description and items.
        Responses are not read. None when the response exceeds
        ``max_response_bytes``. A rate limit or a server error is retried with
        backoff; the last one raises."""
        return _retry_transient_fetch(self._get_capped_json)(
            api=_FORMS_API,
            user_email=user_email,
            url=_FORMS_API_FORM_URL.format(form_id=form_id),
            params={},
            max_response_bytes=max_response_bytes,
        )

    def _fetch_google_doc_once(
        self,
        *,
        user_email: str,
        doc_id: str,
        max_response_bytes: int,
        report_rate_limit: Callable[[Exception], None],
    ) -> dict[str, Any] | None:
        self._spend(DriveQuotaApi.DOCS, DOCS_READ_UNITS, user_email, bulk=True)
        return self._get_capped_json(
            api=DriveQuotaApi.DOCS.value,
            user_email=user_email,
            url=_DOCS_API_DOCUMENT_URL.format(doc_id=doc_id),
            params=_docs_get_params(reads_as_token_user(self)),
            max_response_bytes=max_response_bytes,
            report_rate_limit=report_rate_limit,
        )

    def _get_capped_json(
        self,
        *,
        api: str,
        user_email: str,
        url: str,
        params: dict[str, str],
        max_response_bytes: int,
        report_rate_limit: Callable[[Exception], None] | None = None,
    ) -> dict[str, Any] | None:
        """The JSON body of a GET, streamed so an oversized one is never held
        whole. None when it exceeds ``max_response_bytes``. An error answer
        goes to ``report_rate_limit``. ``api`` labels the request metric."""
        try:
            body = self._read_capped(
                user_email=user_email,
                url=url,
                params=params,
                max_response_bytes=max_response_bytes,
                report_rate_limit=report_rate_limit,
            )
        except Exception as error:
            _record_request(api, _request_outcome(error))
            raise
        _record_request(api, RequestOutcome.OK)
        return None if body is None else json.loads(body)

    def _read_capped(
        self,
        *,
        user_email: str,
        url: str,
        params: dict[str, str],
        max_response_bytes: int,
        report_rate_limit: Callable[[Exception], None] | None,
    ) -> bytearray | None:
        with self._docs_session(user_email).get(
            url, params=params, stream=True, timeout=_DOCS_FETCH_TIMEOUT_SECONDS
        ) as response:
            try:
                response.raise_for_status()
            except requests.HTTPError as error:
                if report_rate_limit is not None:
                    report_rate_limit(error)
                raise
            buffer = bytearray()
            for chunk in response.iter_content(chunk_size=_DOCS_FETCH_CHUNK_SIZE):
                if not chunk:
                    continue
                if len(buffer) + len(chunk) > max_response_bytes:
                    return None
                buffer.extend(chunk)
        return buffer

    @source_operation(
        capabilities={
            CredentialCapability.INDEXING,
            CredentialCapability.EXTERNAL_GROUP_SYNC,
        },
        consumes=OperationConsumes.CREDENTIAL,
    )
    @_translated
    def list_user_emails(self, *, query: str | None = None) -> Iterator[str]:
        """The primary emails of the Workspace domain's users. ``query`` is a
        directory search, e.g. "isAdmin=true"."""
        kwargs: dict[str, Any] = {"domain": self._domain(), "fields": USER_FIELDS}
        if query is not None:
            kwargs["query"] = query
        for user in execute_paginated_retrieval(
            retrieval_function=self._counted_list(
                lambda directory: directory.users().list
            ),
            list_key="users",
            **kwargs,
        ):
            if email := user.get("primaryEmail"):
                yield email

    @source_operation(
        capabilities={CredentialCapability.EXTERNAL_GROUP_SYNC},
        consumes=OperationConsumes.CREDENTIAL,
    )
    @_translated
    def get_admin_user(self) -> GoogleDirectoryUser:
        """The primary admin's directory entry. Fails when the primary admin
        cannot use the Workspace directory API."""
        user = _LimitedRequest(
            self._directory().users().get(userKey=self._auth().primary_admin_email),
            None,
            _ADMIN_API,
        ).execute()
        return GoogleDirectoryUser(
            is_admin=bool(user.get("isAdmin", False)),
            is_delegated_admin=bool(user.get("isDelegatedAdmin", False)),
        )

    @source_operation(
        capabilities={CredentialCapability.EXTERNAL_GROUP_SYNC},
        consumes=OperationConsumes.CREDENTIAL,
    )
    @_translated
    def list_groups(self) -> Iterator[str]:
        """The emails of the Workspace domain's groups."""
        for group in execute_paginated_retrieval(
            retrieval_function=self._counted_list(
                lambda directory: directory.groups().list
            ),
            list_key="groups",
            domain=self._domain(),
            fields=_GROUP_FIELDS,
        ):
            yield group["email"]

    @source_operation(
        capabilities={
            CredentialCapability.INDEXING,
            CredentialCapability.EXTERNAL_GROUP_SYNC,
        },
        consumes=OperationConsumes.CREDENTIAL,
    )
    @_translated
    def list_group_members(self, *, group_email: str) -> Iterator[GoogleGroupMember]:
        """The direct members of a group. Nested groups are not expanded."""
        for member in execute_paginated_retrieval(
            retrieval_function=self._counted_list(
                lambda directory: directory.members().list
            ),
            list_key="members",
            groupKey=group_email,
            fields=_GROUP_MEMBER_FIELDS,
        ):
            yield GoogleGroupMember(email=member.get("email"), type=member.get("type"))

    @source_operation(
        capabilities={CredentialCapability.EXTERNAL_GROUP_SYNC},
        consumes=OperationConsumes.CREDENTIAL,
    )
    @_translated
    def list_folders_with_permissions(
        self, *, user_email: str, continue_on_404_or_403: bool = True
    ) -> Iterator[GoogleDriveFileType]:
        """Every folder the user can see, with its published permissions. By
        default a 403 or 404 ends the listing without an error."""
        yield from execute_paginated_retrieval(
            retrieval_function=self._limited_list(
                lambda drive: drive.files().list, user_email
            ),
            list_key="files",
            continue_on_404_or_403=continue_on_404_or_403,
            corpora=DriveCorpus.ALL_DRIVES.value,
            supportsAllDrives=True,
            includeItemsFromAllDrives=True,
            includePermissionsForView="published",
            fields=_FOLDER_PERMISSION_FIELDS,
            q=f"mimeType = '{DRIVE_FOLDER_TYPE}' and trashed = false",
        )
