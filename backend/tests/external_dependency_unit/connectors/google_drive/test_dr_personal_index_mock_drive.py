"""The Google Drive connector on a personal index token, against the mock
Google Drive server with the real Google client: it indexes only what the
token's user can see, as that user alone, and the batched access check maps
each answer of Drive."""

import base64
import json
import re
import time
from collections.abc import Iterator, Sequence
from datetime import datetime, timedelta, timezone
from functools import cache
from typing import Any

import httpx
import pytest
from scripts.benchmark_google_drive_connector import start_mock_server

from onyx.connectors.exceptions import CredentialExpiredError, CredentialInvalidError
from onyx.connectors.google_drive.connector import GoogleDriveConnector
from onyx.connectors.models import HierarchyNode, SlimDocument
from onyx.connectors.personal_index.models import (
    AccessResult,
    DocumentAccessCheck,
    IntegrationAccessToken,
)
from onyx.connectors.personal_index.token_source import IntegrationTokenSource
from tests.external_dependency_unit.connectors.google_drive.conftest import MockDrive
from tests.external_dependency_unit.connectors.google_drive.test_checkpointed_slim_listing import (
    list_with_resume,
)
from tests.external_dependency_unit.connectors.google_drive.test_drive_entry_points import (
    index_inline,
)
from tests.external_dependency_unit.connectors.google_drive.test_drive_oauth_listing import (
    OAUTH_CORPUS,
)

_FILE_ID_PATTERN = re.compile(r"/(?:d|folders)/([A-Za-z0-9_-]+)")


def _file_id(document_id: str) -> str:
    match = _FILE_ID_PATTERN.search(document_id)
    return match.group(1) if match else document_id


def _slim_ids(batches: object) -> list[str]:
    return [
        doc.id
        for batch in batches  # ty: ignore[not-iterable]
        for doc in batch
        if isinstance(doc, SlimDocument) and not isinstance(doc, HierarchyNode)
    ]


_SCOPE_PREFIX = "https://www.googleapis.com/auth/"
_DRIVE_READONLY = _SCOPE_PREFIX + "drive.readonly"


@pytest.fixture(scope="module")
def mock_drive_url() -> Iterator[str]:
    """Replaces the shared fixture of conftest with a corpus of plain text
    files, which convert without a file store or extraction service."""
    process, url = start_mock_server(
        {"corpus": OAUTH_CORPUS, "latency": {"enabled": False}}
    )
    try:
        yield url
    finally:
        process.terminate()
        process.wait(timeout=30)


def _mock_token(
    email: str,
    scopes: Sequence[str] = (_DRIVE_READONLY,),
    expires_in: int = 3600,
) -> str:
    """An access token the mock server accepts: it keeps no token state."""
    payload = json.dumps(
        {"e": email, "s": list(scopes), "x": int(time.time()) + expires_in},
        separators=(",", ":"),
    ).encode()
    return "mockat." + base64.urlsafe_b64encode(payload).decode().rstrip("=")


class _TokenSource(IntegrationTokenSource):
    """Gives the tokens in order, then the last one again. Counts reads."""

    def __init__(self, *tokens: str) -> None:
        self._tokens = list(tokens)
        self.reads = 0

    @property
    def integration_id(self) -> int:
        return 1

    def get_access_token(self) -> IntegrationAccessToken:
        self.reads += 1
        return IntegrationAccessToken(
            access_token=self._tokens[min(self.reads, len(self._tokens)) - 1],
            expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
        )


def _connector(*tokens: str, **kwargs: Any) -> GoogleDriveConnector:
    settings: dict[str, Any] = {
        "include_my_drives": True,
        "include_files_shared_with_me": True,
        "include_shared_drives": True,
    }
    settings.update(kwargs)
    connector = GoogleDriveConnector(**settings)
    connector.set_integration_token_source(_TokenSource(*tokens))
    return connector


class _Corpus:
    """Who can read what in the mock corpus."""

    def __init__(self, client: httpx.Client) -> None:
        summary = client.get("/_mock/corpus/summary", params={"include_ids": True})
        summary.raise_for_status()
        self.admin: str = summary.json()["admin_email"]
        self.users: list[str] = summary.json()["user_emails"]
        self.readers: dict[str, set[str]] = {}
        self.parents: dict[str, list[str]] = {}
        for file_id in summary.json()["content_file_ids"]:
            described = client.get(f"/_mock/corpus/files/{file_id}").json()
            self.readers[file_id] = set(described["readers"])
            self.parents[file_id] = described["file"]["parents"]
        self.folder_readers: dict[str, set[str]] = {}
        for parents in self.parents.values():
            for folder_id in parents:
                if folder_id not in self.folder_readers:
                    described = client.get(f"/_mock/corpus/files/{folder_id}").json()
                    self.folder_readers[folder_id] = set(described["readers"])

    def user(self) -> str:
        """A user who is not the admin, and who can read some files but not
        all of them."""
        for email in self.users:
            readable = self.readable(email)
            if email != self.admin and 0 < len(readable) < len(self.readers):
                return email
        raise AssertionError("The corpus has no such user")

    def readable(self, email: str) -> set[str]:
        return {f for f, readers in self.readers.items() if email in readers}

    def unreadable(self, email: str) -> set[str]:
        return set(self.readers) - self.readable(email)


@cache
def _corpus(url: str) -> _Corpus:
    with httpx.Client(base_url=url, timeout=30) as client:
        return _Corpus(client)


def _user_content_ids(mock: MockDrive, email: str) -> set[str]:
    response = mock.client.get(f"/_mock/corpus/users/{email}/content-ids")
    response.raise_for_status()
    return set(response.json()["file_ids"])


def _doc(file_id: str) -> DocumentAccessCheck:
    return DocumentAccessCheck(document_id=f"https://drive.google.com/file/d/{file_id}")


def _calls_by_op(mock: MockDrive) -> dict[str, int]:
    return {name: op["count"] for name, op in mock.stats()["ops"].items()}


def test_token_indexes_only_what_its_user_sees(mock_drive: MockDrive) -> None:
    corpus = _corpus(mock_drive.url)
    user = corpus.user()
    expected = _user_content_ids(mock_drive, user)
    assert expected and expected != set(corpus.readers)
    other_users = ",".join(e for e in corpus.users if e != user)

    # specific_user_emails names other users: a token acts only as its user.
    stubs = list_with_resume(
        _connector(_mock_token(user), specific_user_emails=other_users)
    )
    pruning = _slim_ids(_connector(_mock_token(user)).retrieve_all_slim_docs())
    indexed = index_inline(_connector(_mock_token(user)))

    assert stubs.failures == []
    assert {_file_id(stub.id) for stub in stubs.stubs} == expected
    assert {_file_id(doc_id) for doc_id in pruning} == expected
    assert indexed.failures == []
    assert {_file_id(doc_id) for doc_id in indexed.document_ids} == expected
    # The folder path differs by reader, and readers share the copy.
    assert indexed.documents
    for document in indexed.documents:
        assert document.doc_metadata is not None
        assert document.doc_metadata["hierarchy"]["source_path"] == []
    for stub in stubs.stubs:
        assert stub.listing_payload.retriever_email == user  # ty: ignore[unresolved-attribute]

    stats = mock_drive.stats()
    # Every call was made as the user, and none went to the Admin SDK.
    assert set(stats["top_user_units"]) == {user}
    assert not [op for op in stats["ops"] if op.startswith("admin.")]


def test_access_check_answers_as_the_user(mock_drive: MockDrive) -> None:
    corpus = _corpus(mock_drive.url)
    user = corpus.user()
    readable = sorted(corpus.readable(user))[:5]
    unreadable = sorted(corpus.unreadable(user))[:5]
    checks = [_doc(f) for f in [*readable, *unreadable, "doesnotexist"]]
    source = _TokenSource(_mock_token(user))
    connector = GoogleDriveConnector(include_my_drives=True)
    connector.set_integration_token_source(source)
    mock_drive.reset_stats()

    result = connector.check_document_access(checks)

    assert result == {
        **{_doc(f).document_id: AccessResult.GRANTED for f in readable},
        **{_doc(f).document_id: AccessResult.REVOKED for f in unreadable},
        _doc("doesnotexist").document_id: AccessResult.REVOKED,
    }
    calls = _calls_by_op(mock_drive)
    # One files.get per file, and no about.get: the check needs no email.
    assert calls == {"drive.files.get": len(checks)}
    assert set(mock_drive.stats()["top_user_units"]) == {user}
    assert source.reads == 1


def test_access_check_of_folders(mock_drive: MockDrive) -> None:
    corpus = _corpus(mock_drive.url)
    user = corpus.user()
    readable = sorted(f for f, r in corpus.folder_readers.items() if user in r)[:3]
    unreadable = sorted(f for f, r in corpus.folder_readers.items() if user not in r)[
        :3
    ]
    assert readable and unreadable

    result = _connector(_mock_token(user)).check_hierarchy_node_access(
        [*readable, *unreadable]
    )

    assert result == {
        **dict.fromkeys(readable, AccessResult.GRANTED),
        **dict.fromkeys(unreadable, AccessResult.REVOKED),
    }


def test_access_check_sends_one_batch_per_recheck_batch_size(
    mock_drive: MockDrive, monkeypatch: pytest.MonkeyPatch
) -> None:
    corpus = _corpus(mock_drive.url)
    user = corpus.user()
    file_ids = sorted(corpus.readers)
    batches: list[int] = []
    connector = _connector(_mock_token(user))
    check = connector.ops.check_files_access

    def counted(*, file_ids: Sequence[str], timeout_seconds: float) -> Any:
        batches.append(len(file_ids))
        return check(file_ids=file_ids, timeout_seconds=timeout_seconds)

    monkeypatch.setattr(connector.ops, "check_files_access", counted)
    monkeypatch.setattr(GoogleDriveConnector, "recheck_batch_size", 7)

    result = connector.check_document_access([_doc(f) for f in file_ids])

    assert batches == [7] * (len(file_ids) // 7) + (
        [len(file_ids) % 7] if len(file_ids) % 7 else []
    )
    readable = corpus.readable(user)
    assert result == {
        _doc(f).document_id: (
            AccessResult.GRANTED if f in readable else AccessResult.REVOKED
        )
        for f in file_ids
    }


def test_a_refused_token_is_refreshed_once(mock_drive: MockDrive) -> None:
    """Google refuses the first token with a 401. google-auth reads the token
    source again and sends the calls again with the new token."""
    corpus = _corpus(mock_drive.url)
    user = corpus.user()
    file_id = min(corpus.readable(user))
    source = _TokenSource(_mock_token(user, expires_in=-60), _mock_token(user))
    connector = GoogleDriveConnector(include_my_drives=True)
    connector.set_integration_token_source(source)

    assert connector.check_document_access([_doc(file_id)]) == {
        _doc(file_id).document_id: AccessResult.GRANTED
    }
    assert source.reads == 2


def test_a_token_google_keeps_refusing_is_a_credential_error(
    mock_drive: MockDrive,
) -> None:
    user = _corpus(mock_drive.url).user()
    file_id = min(_corpus(mock_drive.url).readable(user))
    expired = _mock_token(user, expires_in=-60)

    with pytest.raises(CredentialExpiredError):
        _connector(expired).check_document_access([_doc(file_id)])
    with pytest.raises(CredentialExpiredError):
        _connector(expired).check_hierarchy_node_access([file_id])
    # Indexing reads the user's email first.
    with pytest.raises(CredentialExpiredError):
        list_with_resume(_connector(expired))


def test_a_token_without_a_drive_scope_is_a_credential_error(
    mock_drive: MockDrive,
) -> None:
    user = _corpus(mock_drive.url).user()
    file_id = min(_corpus(mock_drive.url).readable(user))
    token = _mock_token(user, scopes=[_SCOPE_PREFIX + "gmail.readonly"])

    with pytest.raises(CredentialInvalidError):
        _connector(token).check_document_access([_doc(file_id)])


def test_server_errors_are_unknown(own_mock_drive: MockDrive) -> None:
    corpus = _Corpus(own_mock_drive.client)
    user = corpus.user()
    file_ids = sorted(corpus.readers)[:4]
    own_mock_drive.patch_config({"faults": {"server_error_rate": 1.0}})

    result = _connector(_mock_token(user)).check_document_access(
        [_doc(f) for f in file_ids]
    )

    assert result == {_doc(f).document_id: AccessResult.UNKNOWN for f in file_ids}


def test_rate_limits_are_unknown(own_mock_drive: MockDrive) -> None:
    """The user's quota admits one files.get a minute. Google refuses the
    rest of the batch with 403 userRateLimitExceeded (and the project quota
    with 429): neither is REVOKED."""
    corpus = _Corpus(own_mock_drive.client)
    user = corpus.user()
    readable = sorted(corpus.readable(user))[:2]
    unreadable = sorted(corpus.unreadable(user))[:2]
    own_mock_drive.patch_config({"quota": {"user_units_per_minute": 5}})

    result = _connector(_mock_token(user)).check_document_access(
        [_doc(f) for f in [*readable, *unreadable]]
    )

    answered = [r for r in result.values() if r is not AccessResult.UNKNOWN]
    assert len(answered) == 1
    assert list(result.values()).count(AccessResult.UNKNOWN) == 3
    assert own_mock_drive.stats()["rate_limited"] == 3

    own_mock_drive.patch_config(
        {"quota": {"user_units_per_minute": 325_000, "project_units_per_minute": 5}}
    )
    own_mock_drive.reset_stats()
    result = _connector(_mock_token(user)).check_document_access(
        [_doc(f) for f in unreadable]
    )
    assert set(result.values()) <= {AccessResult.UNKNOWN, AccessResult.REVOKED}
    assert list(result.values()).count(AccessResult.UNKNOWN) >= 1
