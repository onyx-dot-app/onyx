"""The mock Google Drive server's per-user access controls, as the Google
Drive connector sees them with a personal index token: a registered token
acts as its user, a revoked item reads as REVOKED and leaves the user's
listing, an unavailable item reads as UNKNOWN, and an expired token raises a
credential error."""

import re
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from scripts.benchmark_google_drive_connector import start_mock_server

from onyx.connectors.exceptions import CredentialExpiredError
from onyx.connectors.google_drive.connector import GoogleDriveConnector
from onyx.connectors.interfaces import GenerateSlimDocumentOutput
from onyx.connectors.models import HierarchyNode, SlimDocument
from onyx.connectors.personal_index.models import (
    AccessResult,
    DocumentAccessCheck,
    IntegrationAccessToken,
)
from onyx.connectors.personal_index.token_source import IntegrationTokenSource
from tests.integration.mock_services.mock_google_drive_server.mock_gdrive.patch_onyx import (
    point_onyx_at_mock,
)

_FILE_ID_PATTERN = re.compile(r"/(?:d|folders)/([A-Za-z0-9_-]+)")


def _file_id(document_id: str) -> str:
    match = _FILE_ID_PATTERN.search(document_id)
    return match.group(1) if match else document_id


def _slim_ids(batches: GenerateSlimDocumentOutput) -> list[str]:
    return [
        doc.id
        for batch in batches
        for doc in batch
        if isinstance(doc, SlimDocument) and not isinstance(doc, HierarchyNode)
    ]


_CORPUS = {
    "seed": 1,
    "num_users": 3,
    "num_groups": 0,
    "num_shared_drives": 0,
    "files_per_user": 4,
    "folders_per_container": 2,
    "share_fraction": 0.6,
    "shortcut_fraction": 0,
    "mime_weights": {"text/plain": 1.0},
}
_USER = "user1@onyx-mock.test"
_TOKEN = "pi-token-dr-mock"
_DRIVE = "https://www.googleapis.com/auth/drive"


class _OpaqueTokenSource(IntegrationTokenSource):
    """Gives one opaque token, as a user's connection row holds it."""

    @property
    def integration_id(self) -> int:
        return 1

    def get_access_token(self) -> IntegrationAccessToken:
        return IntegrationAccessToken(
            access_token=_TOKEN,
            expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
        )


@pytest.fixture(scope="module")
def mock_drive_url() -> Iterator[str]:
    process, url = start_mock_server({"corpus": _CORPUS, "latency": {"enabled": False}})
    try:
        yield url
    finally:
        process.terminate()
        process.wait(timeout=30)


@pytest.fixture
def control(mock_drive_url: str) -> Iterator[httpx.Client]:
    with (
        point_onyx_at_mock(mock_drive_url),
        httpx.Client(base_url=mock_drive_url, timeout=30) as http,
    ):
        http.post("/_mock/corpus", json=_CORPUS).raise_for_status()
        http.post(
            "/_mock/tokens", json={"token": _TOKEN, "email": _USER, "scopes": [_DRIVE]}
        ).raise_for_status()
        yield http


def _connector() -> GoogleDriveConnector:
    connector = GoogleDriveConnector(
        include_my_drives=True, include_files_shared_with_me=True
    )
    connector.set_integration_token_source(_OpaqueTokenSource())
    return connector


def _visible(control: httpx.Client) -> list[str]:
    response = control.get(f"/_mock/corpus/users/{_USER}/content-ids")
    response.raise_for_status()
    return sorted(response.json()["file_ids"])


def _set_access(control: httpx.Client, file_ids: list[str], access: str) -> None:
    control.post(
        "/_mock/access",
        json={"email": _USER, "file_ids": file_ids, "access": access},
    ).raise_for_status()


def _checks(file_ids: list[str]) -> list[DocumentAccessCheck]:
    return [
        DocumentAccessCheck(document_id=f"https://drive.google.com/file/d/{f}/view")
        for f in file_ids
    ]


def test_revoked_and_unavailable_items_per_user(control: httpx.Client) -> None:
    revoked, unavailable, granted = _visible(control)[:3]
    _set_access(control, [revoked], "revoked")
    _set_access(control, [unavailable], "unavailable")

    results = _connector().check_document_access(
        _checks([revoked, unavailable, granted])
    )

    assert list(results.values()) == [
        AccessResult.REVOKED,
        AccessResult.UNKNOWN,
        AccessResult.GRANTED,
    ]
    assert revoked not in _visible(control)
    assert _connector().check_hierarchy_node_access([revoked]) == {
        revoked: AccessResult.REVOKED
    }

    _set_access(control, [revoked, unavailable], "granted")
    results = _connector().check_document_access(_checks([revoked, unavailable]))
    assert set(results.values()) == {AccessResult.GRANTED}
    assert revoked in _visible(control)


def test_revoked_item_leaves_the_users_index(control: httpx.Client) -> None:
    revoked = _visible(control)[0]
    _set_access(control, [revoked], "revoked")

    listed = {
        _file_id(document_id)
        for document_id in _slim_ids(_connector().retrieve_all_slim_docs())
    }

    assert revoked not in listed
    assert listed == set(_visible(control))


def test_expired_token_raises_a_credential_error(control: httpx.Client) -> None:
    control.post(
        "/_mock/tokens",
        json={"token": _TOKEN, "email": _USER, "scopes": [_DRIVE], "expired": True},
    ).raise_for_status()

    with pytest.raises(CredentialExpiredError):
        _connector().check_document_access(_checks(_visible(control)[:1]))


def test_content_reads_per_file(control: httpx.Client) -> None:
    file_id = _visible(control)[0]
    before = control.get(f"/_mock/stats/files/{file_id}").json()["content_reads"]

    response = control.get(
        f"/drive/v3/files/{file_id}",
        params={"alt": "media"},
        headers={"authorization": f"Bearer {_TOKEN}"},
    )
    response.raise_for_status()

    after = control.get(f"/_mock/stats/files/{file_id}").json()["content_reads"]
    assert (before, after) == (0, 1)
