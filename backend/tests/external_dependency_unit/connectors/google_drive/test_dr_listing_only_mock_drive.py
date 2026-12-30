"""The Google Drive connector as a listing-only user pair (personal index
with an admin content credential), against the mock Google Drive server: the
listing with the user's token lists the files that the user sees, in My
Drive, shared with the user and in the user's shared drives, and downloads
nothing. A file that someone shares later is listed by a listing from the
start, though its modified time did not change."""

import re
import time
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from scripts.benchmark_google_drive_connector import start_mock_server

from onyx.background.indexing.listing_only import connector_can_list_only
from onyx.configs.constants import DocumentSource
from onyx.connectors.google_drive.connector import GoogleDriveConnector
from onyx.connectors.personal_index.build import supports_content_credential
from onyx.connectors.personal_index.models import IntegrationAccessToken
from onyx.connectors.personal_index.token_source import IntegrationTokenSource
from tests.external_dependency_unit.connectors.google_drive.test_checkpointed_slim_listing import (
    list_with_resume,
)
from tests.integration.mock_services.mock_google_drive_server.mock_gdrive.patch_onyx import (
    point_onyx_at_mock,
)

_FILE_ID_PATTERN = re.compile(r"/(?:d|folders)/([A-Za-z0-9_-]+)")
_CORPUS = {
    "seed": 7,
    "num_users": 3,
    "num_groups": 1,
    "num_shared_drives": 2,
    "files_per_shared_drive": 6,
    "files_per_user": 6,
    "folders_per_container": 2,
    "share_fraction": 0.5,
    "shortcut_fraction": 0,
    "mime_weights": {"text/plain": 1.0},
}
_USER = "user1@onyx-mock.test"
_TOKEN = "pi-token-dr-listing-only"
_DRIVE_READONLY = "https://www.googleapis.com/auth/drive.readonly"
_DOWNLOAD_OPS = {"drive.files.get_media", "drive.files.export"}


class _UserTokenSource(IntegrationTokenSource):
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
            "/_mock/tokens",
            json={"token": _TOKEN, "email": _USER, "scopes": [_DRIVE_READONLY]},
        ).raise_for_status()
        http.post("/_mock/stats/reset").raise_for_status()
        yield http


def _connector() -> GoogleDriveConnector:
    """The template's config, on the user's token."""
    connector = GoogleDriveConnector(
        include_my_drives=True,
        include_files_shared_with_me=True,
        include_shared_drives=True,
    )
    connector.set_integration_token_source(_UserTokenSource())
    return connector


def _listed(start: float = 0) -> set[str]:
    listing = list_with_resume(_connector(), start=start)
    assert listing.failures == []
    return {_file_id(stub.id) for stub in listing.stubs}


def _file_id(document_id: str) -> str:
    match = _FILE_ID_PATTERN.search(document_id)
    return match.group(1) if match else document_id


def _visible(control: httpx.Client) -> set[str]:
    response = control.get(f"/_mock/corpus/users/{_USER}/content-ids")
    response.raise_for_status()
    return set(response.json()["file_ids"])


def _set_access(control: httpx.Client, file_ids: list[str], access: str) -> None:
    control.post(
        "/_mock/access",
        json={"email": _USER, "file_ids": file_ids, "access": access},
    ).raise_for_status()


def test_drive_user_pairs_can_list_only() -> None:
    """Template create accepts a Drive content credential, and the
    listing-only attempt accepts the Drive connector."""
    assert supports_content_credential(DocumentSource.GOOGLE_DRIVE)
    assert connector_can_list_only(_connector())


def test_listing_lists_what_the_user_sees_and_downloads_nothing(
    control: httpx.Client,
) -> None:
    summary = control.get("/_mock/corpus/summary", params={"include_ids": True})
    summary.raise_for_status()
    all_files = set(summary.json()["content_file_ids"])
    visible = _visible(control)
    assert visible and visible != all_files

    assert _listed() == visible

    stats = control.get("/_mock/stats").json()
    assert set(stats["top_user_units"]) == {_USER}
    assert not _DOWNLOAD_OPS & set(stats["ops"])
    # The user's shared drives are listed as the user, not through admin
    # access.
    assert "drive.drives.list" in stats["ops"]
    assert not [op for op in stats["ops"] if op.startswith("admin.")]


def test_a_file_shared_later_is_listed_from_the_start(control: httpx.Client) -> None:
    """A share does not change the file's modified time. So an incremental
    listing misses the file, and a listing from the start (the framework
    lists listing-only pairs from the start) finds it."""
    shared_later = min(_visible(control))
    _set_access(control, [shared_later], "revoked")
    assert shared_later not in _listed()

    after_first_listing = time.time()
    _set_access(control, [shared_later], "granted")

    assert shared_later not in _listed(start=after_first_listing)
    assert shared_later in _listed()


def test_an_unshared_file_leaves_the_next_listing(control: httpx.Client) -> None:
    unshared = max(_visible(control))
    assert unshared in _listed()
    _set_access(control, [unshared], "revoked")
    assert unshared not in _listed()
