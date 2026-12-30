"""The Google Drive connector as a personal index source: the user's token in
place of load_credentials, and the batched access re-check with its error
mapping. The gateway's check_files_access is replaced, so these tests make
no Google call (the mock Drive server tests make the real calls)."""

import json
import time
from collections.abc import Sequence
from datetime import datetime, timedelta, timezone
from typing import Any
from unittest.mock import MagicMock, patch

import httplib2
import pytest
from google.auth import _helpers as google_auth_helpers
from googleapiclient.errors import HttpError

from onyx.configs.constants import DocumentSource
from onyx.connectors.exceptions import CredentialExpiredError, CredentialInvalidError
from onyx.connectors.google_drive import doc_conversion, source_operations
from onyx.connectors.google_drive.connector import GoogleDriveConnector
from onyx.connectors.google_drive.doc_conversion import (
    SMART_CHIP_CHAR,
    FileExtractionResult,
)
from onyx.connectors.google_drive.models import DriveBatchResult, GoogleDriveAuth
from onyx.connectors.google_drive.source_operations import (
    GoogleDriveHttpError,
    GoogleDriveRefreshError,
    GoogleDriveSourceOperations,
)
from onyx.connectors.google_utils.google_auth import (
    GOOGLE_REFRESH_THRESHOLD,
    get_integration_token_creds,
)
from onyx.connectors.google_utils.shared_constants import GoogleCredentialKind
from onyx.connectors.interfaces import PermissionRecheckConnector, SourceApiLimiter
from onyx.connectors.models import InputType, TextSection
from onyx.connectors.personal_index.build import (
    build_recheck_connector,
    is_personal_index_eligible,
    reports_workspace,
)
from onyx.connectors.personal_index.models import (
    AccessResult,
    DocumentAccessCheck,
)
from onyx.db.enums import CCPairRole
from onyx.db.models import Connector
from tests.external_dependency_unit.personal_index.pi_fixtures import StaticTokenSource

_USER = "alice@co.com"
_DRIVE_SCOPE = "https://www.googleapis.com/auth/drive.readonly"


def _doc_id(file_id: str) -> str:
    return f"https://docs.google.com/document/d/{file_id}"


def _http_error(status: int, *reasons: str) -> GoogleDriveHttpError:
    return GoogleDriveHttpError(
        status_code=status,
        reasons=reasons,
        access_denied=status in (403, 404),
        message=f"HTTP {status} {reasons}",
    )


def _token_connector(**kwargs: Any) -> GoogleDriveConnector:
    settings: dict[str, Any] = {
        "include_my_drives": True,
        "include_files_shared_with_me": True,
    }
    settings.update(kwargs)
    connector = GoogleDriveConnector(**settings)
    connector.set_integration_token_source(StaticTokenSource(3))
    return connector


class _FakeAccessCheck:
    """Stands in for GoogleDriveSourceOperations.check_files_access. Answers
    per file id: a dict is the file, an exception its error, a missing id no
    answer. ``batch_error`` fails the whole batch."""

    def __init__(
        self,
        answers: dict[str, dict[str, Any] | Exception],
        batch_error: Exception | None = None,
    ) -> None:
        self.answers = answers
        self.batch_error = batch_error
        self.batches: list[list[str]] = []

    def __call__(
        self,
        _ops: GoogleDriveSourceOperations,
        *,
        file_ids: Sequence[str],
        timeout_seconds: float,
    ) -> DriveBatchResult:
        assert timeout_seconds <= 5
        self.batches.append(list(file_ids))
        if self.batch_error is not None:
            raise self.batch_error
        result = DriveBatchResult()
        for file_id in file_ids:
            answer = self.answers.get(file_id)
            if isinstance(answer, Exception):
                result.errors[file_id] = answer
            elif answer is not None:
                result.files[file_id] = answer
        return result


def _patched_check(fake: _FakeAccessCheck) -> Any:
    return patch.object(
        GoogleDriveSourceOperations,
        "check_files_access",
        autospec=True,
        side_effect=fake,
    )


def test_drive_is_a_personal_index_source() -> None:
    assert issubclass(GoogleDriveConnector, PermissionRecheckConnector)
    assert GoogleDriveConnector.same_content_for_every_reader
    assert GoogleDriveConnector.recheck_batch_size == 100
    assert GoogleDriveConnector.personal_index_scopes == (_DRIVE_SCOPE,)
    assert is_personal_index_eligible(DocumentSource.GOOGLE_DRIVE)


@pytest.mark.parametrize(
    "granted,needed,covers",
    [
        (_DRIVE_SCOPE, _DRIVE_SCOPE, True),
        ("https://www.googleapis.com/auth/drive", _DRIVE_SCOPE, True),
        (_DRIVE_SCOPE, "https://www.googleapis.com/auth/drive", False),
        (
            "https://www.googleapis.com/auth/drive.metadata.readonly",
            _DRIVE_SCOPE,
            False,
        ),
        ("https://www.googleapis.com/auth/drive.file", _DRIVE_SCOPE, False),
    ],
)
def test_full_drive_scope_covers_read_only(
    granted: str, needed: str, covers: bool
) -> None:
    assert GoogleDriveConnector.personal_index_scope_covers(granted, needed) is covers


def test_budget_key_is_the_integration() -> None:
    """Drive's quota is per Cloud project (the integration's OAuth client) and
    per user. The limiter gets the user from the token, so the key must not
    name the user or the credential."""
    connector = _token_connector()
    assert connector.source_api_budget_key(StaticTokenSource(11)) == "integration:11"


def test_token_mode_acts_only_as_the_token_user() -> None:
    connector = _token_connector(specific_user_emails="bob@co.com,carol@co.com")
    with patch.object(
        GoogleDriveSourceOperations,
        "authenticate",
        autospec=True,
        return_value=GoogleDriveAuth(
            kind=GoogleCredentialKind.OAUTH, primary_admin_email=_USER
        ),
    ) as authenticate:
        assert not connector.is_service_account
        assert connector._get_all_user_emails() == [_USER]
        assert connector.primary_admin_email == _USER
        assert connector.google_domain == "co.com"
    # The email is read once, at its first use.
    assert authenticate.call_count == 1


def test_token_mode_reads_no_email_before_its_first_use() -> None:
    with patch.object(
        GoogleDriveSourceOperations, "authenticate", autospec=True
    ) as authenticate:
        connector = _token_connector()
        assert not connector._credentials_missing()
    authenticate.assert_not_called()


def test_token_mode_gets_the_limiter() -> None:
    limiter = MagicMock(spec=SourceApiLimiter)
    connector = GoogleDriveConnector(include_my_drives=True)
    connector.set_source_api_limiter(limiter)
    connector.set_integration_token_source(StaticTokenSource(3))
    assert connector.ops._limiter() is limiter


def test_build_recheck_connector_for_a_drive_template() -> None:
    template = Connector(
        name="drive-template",
        source=DocumentSource.GOOGLE_DRIVE,
        input_type=InputType.POLL,
        connector_specific_config={
            "include_my_drives": True,
            "include_files_shared_with_me": True,
        },
    )
    token_source = StaticTokenSource(3)
    connector = build_recheck_connector(template, token_source)
    assert isinstance(connector, GoogleDriveConnector)
    assert connector._integration_token_source is token_source


@pytest.mark.parametrize(
    "answer, expected",
    [
        ({"id": "f", "trashed": False}, AccessResult.GRANTED),
        ({"id": "f"}, AccessResult.GRANTED),
        # The user moved the file to the trash: indexing skips it too.
        ({"id": "f", "trashed": True}, AccessResult.REVOKED),
        (_http_error(404, "notFound"), AccessResult.REVOKED),
        (_http_error(403, "forbidden"), AccessResult.REVOKED),
        (_http_error(403, "insufficientFilePermissions"), AccessResult.REVOKED),
        (_http_error(403, "userRateLimitExceeded"), AccessResult.UNKNOWN),
        (_http_error(403, "rateLimitExceeded"), AccessResult.UNKNOWN),
        (_http_error(429, "rateLimitExceeded"), AccessResult.UNKNOWN),
        (_http_error(500, "backendError"), AccessResult.UNKNOWN),
        (_http_error(503, "backendError"), AccessResult.UNKNOWN),
        (_http_error(403, "accessNotConfigured"), AccessResult.UNKNOWN),
        (_http_error(403, "domainPolicy"), AccessResult.UNKNOWN),
        (_http_error(403), AccessResult.UNKNOWN),
        (_http_error(400, "badRequest"), AccessResult.UNKNOWN),
        (TimeoutError("timed out"), AccessResult.UNKNOWN),
    ],
)
def test_document_answer_mapping(
    answer: dict[str, Any] | Exception, expected: AccessResult
) -> None:
    fake = _FakeAccessCheck({"f": answer})
    with _patched_check(fake):
        result = _token_connector().check_document_access(
            [DocumentAccessCheck(document_id=_doc_id("f"))]
        )
    assert result == {_doc_id("f"): expected}


def _google_error(status: int, errors_reason: str, info_reason: str) -> Exception:
    """A Drive error as Google sends it: the classic ``errors[]`` and the
    ``details[]`` ErrorInfo, through googleapiclient's HttpError."""
    body = {
        "error": {
            "code": status,
            "message": "The request failed.",
            "errors": [{"domain": "usageLimits", "reason": errors_reason}],
            "details": [
                {
                    "@type": "type.googleapis.com/google.rpc.ErrorInfo",
                    "reason": info_reason,
                    "domain": "googleapis.com",
                }
            ],
        }
    }
    error = HttpError(httplib2.Response({"status": status}), json.dumps(body).encode())
    return source_operations._translate(error)


@pytest.mark.parametrize(
    "errors_reason, info_reason, expected",
    [
        # googleapiclient keeps only details[] when the body has both lists.
        ("rateLimitExceeded", "RATE_LIMIT_EXCEEDED", AccessResult.UNKNOWN),
        ("userRateLimitExceeded", "RATE_LIMIT_EXCEEDED", AccessResult.UNKNOWN),
        ("dailyLimitExceeded", "RATE_LIMIT_EXCEEDED", AccessResult.UNKNOWN),
        ("quotaExceeded", "SERVICE_QUOTA_EXCEEDED", AccessResult.UNKNOWN),
        ("domainPolicy", "ACCESS_DENIED", AccessResult.UNKNOWN),
        ("insufficientFilePermissions", "ACCESS_DENIED", AccessResult.REVOKED),
    ],
)
def test_a_google_403_body_maps_by_every_reason(
    errors_reason: str, info_reason: str, expected: AccessResult
) -> None:
    """A rate limit or a quota never reads as a lost access (REVOKED)."""
    error = _google_error(403, errors_reason, info_reason)
    fake = _FakeAccessCheck({"f": error})
    with _patched_check(fake):
        result = _token_connector().check_document_access(
            [DocumentAccessCheck(document_id=_doc_id("f"))]
        )
    assert result == {_doc_id("f"): expected}


@pytest.mark.parametrize(
    "error, raised",
    [
        (_http_error(401, "authError"), CredentialExpiredError),
        (GoogleDriveRefreshError("invalid_grant"), CredentialExpiredError),
        (_http_error(403, "insufficientPermissions"), CredentialInvalidError),
        (_http_error(403, "ACCESS_TOKEN_SCOPE_INSUFFICIENT"), CredentialInvalidError),
    ],
)
def test_refused_token_on_one_file_raises(
    error: Exception, raised: type[Exception]
) -> None:
    """A refused token says nothing about the file: it is never REVOKED."""
    fake = _FakeAccessCheck({"a": {"id": "a"}, "f": error})
    with _patched_check(fake), pytest.raises(raised):
        _token_connector().check_document_access(
            [
                DocumentAccessCheck(document_id=_doc_id("a")),
                DocumentAccessCheck(document_id=_doc_id("f")),
            ]
        )


@pytest.mark.parametrize(
    "batch_error, raised",
    [
        (_http_error(401, "authError"), CredentialExpiredError),
        (GoogleDriveRefreshError("expired"), CredentialExpiredError),
        (CredentialExpiredError("needs reconnect"), CredentialExpiredError),
        (_http_error(403, "insufficientPermissions"), CredentialInvalidError),
        (_http_error(500, "backendError"), None),
        (_http_error(429, "rateLimitExceeded"), None),
        (TimeoutError("timed out"), None),
        (ConnectionError("reset"), None),
    ],
)
def test_failed_batch(batch_error: Exception, raised: type[Exception] | None) -> None:
    fake = _FakeAccessCheck({}, batch_error=batch_error)
    checks = [DocumentAccessCheck(document_id=_doc_id(f)) for f in ("a", "b")]
    with _patched_check(fake):
        if raised is not None:
            with pytest.raises(raised):
                _token_connector().check_document_access(checks)
            return
        result = _token_connector().check_document_access(checks)
    assert result == {
        _doc_id("a"): AccessResult.UNKNOWN,
        _doc_id("b"): AccessResult.UNKNOWN,
    }


def test_batches_left_at_the_deadline_stay_unknown() -> None:
    """The framework abandons the call at its deadline, with every answer
    of the call. The connector sends no batch after it."""
    fake = _FakeAccessCheck({"a": {"id": "a"}})
    with _patched_check(fake):
        result = _token_connector().check_document_access(
            [DocumentAccessCheck(document_id=_doc_id("a"))],
            deadline_monotonic=time.monotonic() - 1,
        )
    assert fake.batches == []
    assert result == {_doc_id("a"): AccessResult.UNKNOWN}


def test_a_missing_answer_and_an_unparsed_id_are_unknown() -> None:
    fake = _FakeAccessCheck({"a": {"id": "a"}})
    with _patched_check(fake):
        result = _token_connector().check_document_access(
            [
                DocumentAccessCheck(document_id=_doc_id("a")),
                DocumentAccessCheck(document_id=_doc_id("b")),
                DocumentAccessCheck(document_id="https://example.com/not-drive"),
                DocumentAccessCheck(document_id=_doc_id("bad%2Fid")),
            ]
        )
    assert result == {
        _doc_id("a"): AccessResult.GRANTED,
        _doc_id("b"): AccessResult.UNKNOWN,
        "https://example.com/not-drive": AccessResult.UNKNOWN,
        _doc_id("bad%2Fid"): AccessResult.UNKNOWN,
    }
    assert fake.batches == [["a", "b"]]


def test_checks_are_batched_by_100() -> None:
    file_ids = [f"f{i}" for i in range(250)]
    fake = _FakeAccessCheck({file_id: {"id": file_id} for file_id in file_ids})
    checks = [DocumentAccessCheck(document_id=_doc_id(f)) for f in file_ids]
    # Two document ids of one file: one call.
    checks.append(
        DocumentAccessCheck(
            document_id=f"https://drive.google.com/file/d/{file_ids[0]}"
        )
    )
    with _patched_check(fake):
        result = _token_connector().check_document_access(checks)
    assert [len(batch) for batch in fake.batches] == [100, 100, 50]
    assert sum(fake.batches, []) == file_ids
    assert set(result.values()) == {AccessResult.GRANTED}
    assert len(result) == 251


def test_one_failed_batch_leaves_the_others() -> None:
    file_ids = [f"f{i}" for i in range(150)]

    class _SecondBatchFails(_FakeAccessCheck):
        def __call__(
            self,
            _ops: GoogleDriveSourceOperations,
            *,
            file_ids: Sequence[str],
            timeout_seconds: float,
        ) -> DriveBatchResult:
            self.batch_error = TimeoutError() if self.batches else None
            return super().__call__(
                _ops, file_ids=file_ids, timeout_seconds=timeout_seconds
            )

    fake = _SecondBatchFails({file_id: {"id": file_id} for file_id in file_ids})
    with _patched_check(fake):
        result = _token_connector().check_document_access(
            [DocumentAccessCheck(document_id=_doc_id(f)) for f in file_ids]
        )
    assert [result[_doc_id(f)] for f in file_ids[:100]] == [AccessResult.GRANTED] * 100
    assert [result[_doc_id(f)] for f in file_ids[100:]] == [AccessResult.UNKNOWN] * 50


def test_folder_checks() -> None:
    fake = _FakeAccessCheck(
        {
            "folder_ok": {"id": "folder_ok"},
            "drive_root": {"id": "drive_root"},
            "folder_gone": _http_error(404, "notFound"),
            "folder_trashed": {"id": "folder_trashed", "trashed": True},
            "folder_busy": _http_error(429, "rateLimitExceeded"),
        }
    )
    node_ids = [
        "folder_ok",
        "drive_root",
        "folder_gone",
        "folder_trashed",
        "folder_busy",
        "not a drive id",
    ]
    with _patched_check(fake):
        result = _token_connector().check_hierarchy_node_access(node_ids)
    assert result == {
        "folder_ok": AccessResult.GRANTED,
        "drive_root": AccessResult.GRANTED,
        "folder_gone": AccessResult.REVOKED,
        "folder_trashed": AccessResult.REVOKED,
        "folder_busy": AccessResult.UNKNOWN,
        "not a drive id": AccessResult.UNKNOWN,
    }
    assert fake.batches == [node_ids[:5]]


def test_folder_check_raises_on_a_refused_token() -> None:
    fake = _FakeAccessCheck({"folder": _http_error(401, "authError")})
    with _patched_check(fake), pytest.raises(CredentialExpiredError):
        _token_connector().check_hierarchy_node_access(["folder"])


def test_the_check_needs_a_token_source() -> None:
    connector = GoogleDriveConnector(include_my_drives=True)
    with pytest.raises(RuntimeError):
        connector.check_document_access([DocumentAccessCheck(document_id=_doc_id("a"))])


def test_the_gateway_check_refuses_a_service_account() -> None:
    ops = GoogleDriveSourceOperations(credentials_provider=MagicMock())
    ops._cached_creds = MagicMock()  # not an OAuth credential
    with pytest.raises(ValueError):
        ops.check_files_access(file_ids=["a"], timeout_seconds=1)
    with pytest.raises(ValueError):
        ops.check_files_access(
            file_ids=[f"f{i}" for i in range(101)], timeout_seconds=1
        )


def _naive_utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def test_token_creds_read_the_token_source() -> None:
    expires_at = datetime.now(timezone.utc) + timedelta(hours=1)
    source = StaticTokenSource(3, ("first", expires_at), ("second", expires_at))
    creds = get_integration_token_creds(source)
    assert not creds.valid
    assert creds.refresh_token is None

    creds.refresh(MagicMock())
    assert creds.token == "first"
    assert creds.valid
    assert creds.expiry == expires_at.replace(tzinfo=None)

    # A 401 makes google-auth refresh again: the source is read again.
    creds.refresh(MagicMock())
    assert creds.token == "second"
    assert source.reads == 2


def test_token_without_expiry_is_read_again_later() -> None:
    creds = get_integration_token_creds(StaticTokenSource(3))
    creds.refresh(MagicMock())
    assert creds.valid
    assert creds.expiry is not None
    lifetime = creds.expiry - _naive_utc_now()
    assert timedelta(minutes=4) < lifetime <= timedelta(minutes=5)


def test_token_near_its_expiry_is_used_for_a_short_time() -> None:
    """google-auth refuses a token inside its refresh threshold. The token
    source passes on a token with 2 minutes left, so the credential uses it
    for a short time and then reads the source again."""
    expires_at = datetime.now(timezone.utc) + timedelta(minutes=2)
    creds = get_integration_token_creds(StaticTokenSource(3, ("t", expires_at)))
    creds.refresh(MagicMock())
    assert creds.valid
    assert creds.expiry is not None
    assert creds.expiry - _naive_utc_now() <= GOOGLE_REFRESH_THRESHOLD + timedelta(
        seconds=30
    )


def test_local_refresh_threshold_covers_google_auth() -> None:
    # A test may read the private constant; application code may not.
    assert GOOGLE_REFRESH_THRESHOLD >= google_auth_helpers.REFRESH_THRESHOLD


def test_token_source_error_reaches_the_caller() -> None:
    creds = get_integration_token_creds(
        StaticTokenSource(3, error=CredentialExpiredError("needs reconnect"))
    )
    with pytest.raises(CredentialExpiredError):
        creds.refresh(MagicMock())


def _admin_ops() -> GoogleDriveSourceOperations:
    return GoogleDriveSourceOperations(credentials_provider=MagicMock())


def _fetched_doc_params(ops: GoogleDriveSourceOperations) -> dict[str, str]:
    with patch.object(
        GoogleDriveSourceOperations, "_get_capped_json", autospec=True, return_value={}
    ) as get_json:
        ops.fetch_google_doc(user_email=_USER, doc_id="doc", max_response_bytes=10)
    return get_json.call_args.kwargs["params"]


def test_token_user_reads_docs_without_suggestions() -> None:
    """Docs shows suggested edits inline to an editor and hides them from a
    viewer. Users share one indexed copy, so a token reads none."""
    assert _fetched_doc_params(_token_connector().ops) == {
        "includeTabsContent": "true",
        "suggestionsViewMode": "PREVIEW_WITHOUT_SUGGESTIONS",
    }


def test_admin_doc_read_is_unchanged() -> None:
    assert _fetched_doc_params(_admin_ops()) == {"includeTabsContent": "true"}


def _admin_connector(role: CCPairRole, *, role_first: bool) -> GoogleDriveConnector:
    """A connector on an admin credential, with the role set before or after
    the credential loads."""
    connector = GoogleDriveConnector(include_shared_drives=True)
    if role_first:
        connector.set_personal_index_role(role)
    with patch.object(
        GoogleDriveSourceOperations,
        "authenticate",
        autospec=True,
        return_value=GoogleDriveAuth(
            kind=GoogleCredentialKind.SERVICE_ACCOUNT,
            primary_admin_email="admin@Example.com",
        ),
    ):
        connector.load_credentials({"google_primary_admin": "admin@Example.com"})
    if not role_first:
        connector.set_personal_index_role(role)
    return connector


@pytest.mark.parametrize("role_first", [True, False])
def test_content_pair_reads_docs_without_suggestions(role_first: bool) -> None:
    """The content pair's admin credential can be an editor of a Doc. Its
    copy is shared by every user whose listing has the file."""
    connector = _admin_connector(CCPairRole.CONTENT, role_first=role_first)

    assert _fetched_doc_params(connector.ops) == {
        "includeTabsContent": "true",
        "suggestionsViewMode": "PREVIEW_WITHOUT_SUGGESTIONS",
    }


def test_standard_pair_doc_read_is_unchanged() -> None:
    connector = _admin_connector(CCPairRole.STANDARD, role_first=False)

    assert _fetched_doc_params(connector.ops) == {"includeTabsContent": "true"}


def test_the_workspace_is_the_google_domain() -> None:
    connector = _admin_connector(CCPairRole.CONTENT, role_first=False)

    assert connector.personal_index_workspace() == "example.com"
    assert reports_workspace(DocumentSource.GOOGLE_DRIVE)


def _google_doc() -> dict[str, Any]:
    return {
        "id": "doc",
        "name": "Doc",
        "mimeType": "application/vnd.google-apps.document",
        "webViewLink": _doc_id("doc"),
    }


def _read_doc(
    ops: GoogleDriveSourceOperations,
    sections: list[TextSection] | None,
    size_threshold: int = 10_000,
) -> tuple[FileExtractionResult, MagicMock]:
    with (
        patch.object(doc_conversion, "_advanced_doc_sections", return_value=sections),
        patch.object(
            GoogleDriveSourceOperations,
            "export_file",
            autospec=True,
            return_value=b"exported text",
        ) as export,
    ):
        result = doc_conversion._read_google_doc(
            _google_doc(), ops, _USER, False, size_threshold, None
        )
    return result, export


def test_token_user_never_exports_a_google_doc() -> None:
    """Google does not document whether the Drive export holds suggested
    edits, so a token user reads a Doc only through the Docs API. A smart
    chip that only the export resolves stays unresolved."""
    ops = _token_connector().ops
    sections = [TextSection(link=_doc_id("doc"), text=f"see {SMART_CHIP_CHAR}")]

    result, export = _read_doc(ops, sections)
    assert result.sections == sections
    assert result.skip_reason is None
    export.assert_not_called()

    result, export = _read_doc(ops, None)
    assert result.sections == []
    assert result.skip_reason is not None
    export.assert_not_called()

    big = [TextSection(link=_doc_id("doc"), text="x" * 101)]
    result, export = _read_doc(ops, big, size_threshold=100)
    assert result.sections == []
    assert result.skip_reason is not None
    export.assert_not_called()


def test_admin_still_exports_a_doc_with_smart_chips() -> None:
    sections = [TextSection(link=_doc_id("doc"), text=f"see {SMART_CHIP_CHAR}")]
    _, export = _read_doc(_admin_ops(), sections)
    export.assert_called_once()


@pytest.mark.parametrize(
    "error",
    [
        CredentialExpiredError("refused"),
        CredentialInvalidError("refused"),
        _http_error(401),
    ],
)
def test_a_refused_token_during_the_docs_read_fails_the_document(
    error: Exception,
) -> None:
    """A refused token is not a Docs API failure: the document fails and is
    not skipped as having no text."""
    ops = _token_connector().ops
    with (
        patch.object(
            GoogleDriveSourceOperations,
            "fetch_google_doc",
            autospec=True,
            side_effect=error,
        ),
        pytest.raises(type(error)),
    ):
        doc_conversion._read_google_doc(_google_doc(), ops, _USER, False, 10_000, None)


def test_the_token_user_email_read_has_a_timeout() -> None:
    with (
        patch.object(
            source_operations,
            "build_google_service",
            side_effect=RuntimeError("stop"),
        ) as build,
        pytest.raises(RuntimeError),
    ):
        source_operations._token_user_email(MagicMock())

    assert build.call_args.kwargs["timeout_seconds"] > 0
