"""The personal index end to end with Google Drive, through the mock Google
Drive server: users connect one Drive template with their own tokens, search
only their own files, and lose a file or folder when Drive says that they
lost it.

The API runs in this process, and the Celery workers start after collection
and serve every module of the session. This module sends the Google calls of
both to the mock only during its tests: ``point_onyx_at_mock`` for this
process, and for the workers and their indexing processes a switch file
(``route_new_processes_through_switch`` at import, before the workers start,
and ``mock_switch_on`` while the mock runs). The other modules' workers keep
calling Google."""

import os
import re
import tempfile
from collections.abc import Callable, Iterator
from typing import Any
from uuid import uuid4

import httpx
import pytest
from pydantic import BaseModel, ConfigDict
from scripts.benchmark_google_drive_connector import (
    free_port,
    start_mock_server,
)
from sqlalchemy import select
from tenacity import (
    RetryCallState,
    Retrying,
    retry_if_result,
    stop_after_delay,
    wait_fixed,
)

from onyx.configs.constants import DocumentSource
from onyx.context.search.models import RecheckNoticeReason
from onyx.db.connector_credential_pair import get_connector_credential_pair_from_id
from onyx.db.document import get_documents_for_cc_pair
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import HierarchyNodeType, IndexingStatus
from onyx.db.models import (
    Document,
    HierarchyNode,
    HierarchyNodeByConnectorCredentialPair,
)
from onyx.db.search_settings import get_current_search_settings
from onyx.document_index.opensearch.client import OpenSearchIndexClient
from onyx.server.query_and_chat.streaming_models import StreamingType
from tests.integration.common_utils.constants import API_SERVER_URL
from tests.integration.common_utils.http_client import client
from tests.integration.common_utils.managers.chat import ChatSessionManager
from tests.integration.common_utils.managers.index_attempt import IndexAttemptManager
from tests.integration.common_utils.managers.mock_llm import (
    MockLLMScript,
    tool_call_reply,
)
from tests.integration.common_utils.managers.user import UserManager
from tests.integration.common_utils.personal_index import (
    connect_user,
    create_oauth_integration,
    create_user_connection,
    user_token,
)
from tests.integration.common_utils.test_models import DATestUser
from tests.integration.mock_services.mock_google_drive_server.mock_gdrive.api import (
    FileAccess,
)
from tests.integration.mock_services.mock_google_drive_server.mock_gdrive.patch_onyx import (
    mock_switch_on,
    point_onyx_at_mock,
    route_new_processes_through_switch,
)
from tests.integration.mock_services.mock_llm_server.models import (
    Reply,
    RequestConditions,
    ToolCall,
)

pytestmark = pytest.mark.skipif(
    os.environ.get("RUN_EE_TESTS", "").lower() != "true",
    reason="The personal index re-check is enterprise only",
)

_SCOPE_PREFIX = "https://www.googleapis.com/auth/"
# The Drive plugin's grant. It covers the index's drive.readonly.
_DRIVE = _SCOPE_PREFIX + "drive"
_DRIVE_READONLY = _SCOPE_PREFIX + "drive.readonly"
_FOLDER_MIME = "application/vnd.google-apps.folder"
_ALICE_DRIVE = "user1@onyx-mock.test"
_BOB_DRIVE = "user2@onyx-mock.test"
# Small, with shares between the two users. Text files and Google Docs need
# no extraction service.
_CORPUS: dict[str, Any] = {
    "seed": 1,
    "num_users": 3,
    "num_groups": 0,
    "num_shared_drives": 0,
    "files_per_user": 4,
    "folders_per_container": 2,
    "share_fraction": 0.6,
    "shortcut_fraction": 0,
    "mime_weights": {"text/plain": 1.0, "application/vnd.google-apps.document": 1.0},
}
_WAIT_S = 180


# The workers start after collection, so they get the switch now. The switch
# is off until the mock_drive_url fixture turns it on.
_MOCK_DRIVE_PORT = free_port()
_MOCK_SWITCH = os.path.join(
    tempfile.gettempdir(), f"onyx-mock-gdrive-switch-{os.getpid()}-{uuid4().hex}"
)
route_new_processes_through_switch(_MOCK_SWITCH)


def _poll[T](read: Callable[[], T], done: Callable[[T], bool], message: str) -> T:
    def fail(_: RetryCallState) -> T:
        pytest.fail(message)

    retrying = Retrying(
        retry=retry_if_result(lambda value: not done(value)),
        stop=stop_after_delay(_WAIT_S),
        wait=wait_fixed(1),
        retry_error_callback=fail,
    )
    return retrying(read)


@pytest.fixture(autouse=True)
def _reset_first(reset: None) -> None:  # noqa: ARG001
    """Reset before the user fixtures run, so the reset never deletes the
    users that a test asked for."""


@pytest.fixture(scope="module")
def mock_drive_url() -> Iterator[str]:
    process, url = start_mock_server(
        {"corpus": _CORPUS, "latency": {"enabled": False}}, port=_MOCK_DRIVE_PORT
    )
    try:
        with mock_switch_on(_MOCK_SWITCH, url):
            yield url
    finally:
        process.terminate()
        process.wait(timeout=30)


class _MockDrive:
    """The control endpoints of the mock Drive server."""

    def __init__(self, http: httpx.Client) -> None:
        self._http = http

    def register_token(
        self, token: str, email: str, scopes: list[str], expired: bool = False
    ) -> None:
        self._http.post(
            "/_mock/tokens",
            json={"token": token, "email": email, "scopes": scopes, "expired": expired},
        ).raise_for_status()

    def set_access(self, email: str, file_ids: list[str], access: FileAccess) -> None:
        self._http.post(
            "/_mock/access",
            json={"email": email, "file_ids": file_ids, "access": access},
        ).raise_for_status()

    def visible_files(self, email: str) -> set[str]:
        response = self._http.get(f"/_mock/corpus/users/{email}/content-ids")
        response.raise_for_status()
        return set(response.json()["file_ids"])

    def file(self, file_id: str) -> dict[str, Any] | None:
        response = self._http.get(f"/_mock/corpus/files/{file_id}")
        if response.status_code == 404:
            return None
        response.raise_for_status()
        return response.json()["file"]

    def content_reads(self, file_id: str) -> int:
        response = self._http.get(f"/_mock/stats/files/{file_id}")
        response.raise_for_status()
        return int(response.json()["content_reads"])


@pytest.fixture
def drive(mock_drive_url: str) -> Iterator[_MockDrive]:
    """A new Workspace for each test: no tokens, no access changes, no
    stats."""
    with (
        point_onyx_at_mock(mock_drive_url),
        httpx.Client(base_url=mock_drive_url, timeout=30) as http,
    ):
        http.post("/_mock/corpus", json=_CORPUS).raise_for_status()
        yield _MockDrive(http)


class _Reader(BaseModel):
    """An Onyx user, the Drive user of their token, and their user pair."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    user: DATestUser
    drive_email: str
    pair_id: int


class _Setup(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    admin: DATestUser
    integration_id: int
    template_id: int


def _create_drive_template(admin: DATestUser) -> _Setup:
    integration_id = create_oauth_integration(admin)
    response = client.post(
        f"{API_SERVER_URL}/manage/admin/personal-index/templates",
        json={
            "name": f"pi-drive-{uuid4().hex[:8]}",
            "source": DocumentSource.GOOGLE_DRIVE.value,
            "input_type": "poll",
            "connector_specific_config": {
                "include_my_drives": True,
                "include_files_shared_with_me": True,
                "include_shared_drives": False,
            },
            "integration_id": integration_id,
            "connect_public": True,
        },
        headers=admin.headers,
    )
    response.raise_for_status()
    return _Setup(
        admin=admin,
        integration_id=integration_id,
        template_id=response.json()["connector_id"],
    )


def _index_once(pair_id: int, admin: DATestUser) -> None:
    attempt = IndexAttemptManager.wait_for_index_attempt_start(
        cc_pair_id=pair_id, user_performing_action=admin
    )
    IndexAttemptManager.wait_for_index_attempt_completion(
        index_attempt_id=attempt.id, cc_pair_id=pair_id, user_performing_action=admin
    )
    finished = IndexAttemptManager.get_index_attempt_by_id(
        index_attempt_id=attempt.id, cc_pair_id=pair_id, user_performing_action=admin
    )
    assert finished.status == IndexingStatus.SUCCESS, finished.error_msg


def _connect_reader(
    drive: _MockDrive, setup: _Setup, name: str, drive_email: str, scope: str
) -> _Reader:
    """A user who signed in to Google as ``drive_email`` with ``scope``,
    connects the template with no new sign-in, and waits for the first
    index."""
    user = UserManager.create(name=f"pi_dr_{name}_{uuid4().hex[:6]}")
    drive.register_token(user_token(user), drive_email, [scope])
    create_user_connection(setup.integration_id, user, scopes=[scope])
    pair_id = connect_user(setup.template_id, user)
    _index_once(pair_id, setup.admin)
    _wait_for_metadata_sync(pair_id)
    return _Reader(user=user, drive_email=drive_email, pair_id=pair_id)


def _wait_for_metadata_sync(pair_id: int) -> None:
    """A file that another pair indexed first gets this pair's row with no
    new chunks; the metadata sync then writes the user's access to them."""

    def unsynced() -> list[str]:
        with get_session_with_current_tenant() as db_session:
            return [
                document.id
                for document in get_documents_for_cc_pair(db_session, pair_id)
                if document.last_modified is not None
                and (
                    document.last_synced is None
                    or document.last_synced < document.last_modified
                )
            ]

    _poll(
        unsynced,
        lambda ids: not ids,
        f"The metadata sync did not write the access of pair {pair_id}",
    )
    # The sync's bulk update does not refresh the index: make the new
    # access searchable before the test searches.
    with get_session_with_current_tenant() as db_session:
        index_name = get_current_search_settings(db_session).index_name
    OpenSearchIndexClient(index_name=index_name).refresh_index()


_FILE_ID_PATTERN = re.compile(r"/d/([A-Za-z0-9_-]+)")


def _file_id(document_id: str) -> str:
    match = _FILE_ID_PATTERN.search(document_id)
    assert match is not None, document_id
    return match.group(1)


def _pair_files(pair_id: int) -> dict[str, str]:
    """The Drive file ID of each document the pair holds, to its document
    ID."""
    with get_session_with_current_tenant() as db_session:
        documents = get_documents_for_cc_pair(db_session, pair_id)
    files: dict[str, str] = {}
    for document in documents:
        files[_file_id(document.id)] = document.id
    return files


def _document_exists(document_id: str) -> bool:
    with get_session_with_current_tenant() as db_session:
        return db_session.get(Document, document_id) is not None


def _pair_exists(pair_id: int) -> bool:
    with get_session_with_current_tenant() as db_session:
        return get_connector_credential_pair_from_id(db_session, pair_id) is not None


class _Search(BaseModel):
    document_ids: set[str]
    notices: list[dict[str, Any]]

    def reasons(self) -> list[RecheckNoticeReason]:
        return [RecheckNoticeReason(notice["reason"]) for notice in self.notices]


def _search(mock_llm: MockLLMScript, user: DATestUser, query: str) -> _Search:
    """One chat turn in a new chat session in which the model searches for
    ``query``. Returns the documents of the search step and its personal
    index notices."""
    tag = f"pi-dr-{uuid4().hex[:12]}"
    call = ToolCall(
        id=f"call_{tag.replace('-', '_')}",
        name="internal_search",
        arguments={"queries": [query]},
    )
    mock_llm.conversation(
        tag,
        tool_call_reply(call, tool_choice="auto"),
        Reply(text="Done.", conditions=RequestConditions(has_results_for=[call.id])),
        conditions=RequestConditions(prompt_contains=[tag]),
    )
    chat_session = ChatSessionManager.create(user_performing_action=user)
    response = ChatSessionManager.send_message(
        chat_session_id=chat_session.id,
        message=f"{tag}: find {query}",
        user_performing_action=user,
    )
    assert response.error is None, response.error
    objects = [packet["obj"] for packet in response.packets]
    # The integration reset keeps OpenSearch, so chunks of earlier tests (for
    # example a public agent file) can match the query. Only Drive documents
    # belong to this test.
    document_ids = {
        document["document_id"]
        for obj in objects
        if obj.get("type") == StreamingType.SEARCH_TOOL_DOCUMENTS_DELTA.value
        for document in obj["documents"]
        if document["source_type"] == DocumentSource.GOOGLE_DRIVE.value
    }
    filter_deltas = [
        obj
        for obj in objects
        if obj.get("type") == StreamingType.SEARCH_TOOL_FILTER_DELTA.value
    ]
    # Each filter packet holds every notice so far.
    notices = filter_deltas[-1].get("recheck_notices", []) if filter_deltas else []
    return _Search(document_ids=document_ids, notices=notices)


def _file_name(drive: _MockDrive, file_id: str) -> str:
    file = drive.file(file_id)
    assert file is not None, file_id
    return str(file["name"]).removesuffix(".txt")


def _shared_and_own_files(drive: _MockDrive) -> tuple[str, str, str]:
    """A file both users see, one only Alice sees, and one only Bob sees."""
    alice = drive.visible_files(_ALICE_DRIVE)
    bob = drive.visible_files(_BOB_DRIVE)
    shared, alice_only, bob_only = alice & bob, alice - bob, bob - alice
    assert shared and alice_only and bob_only, "The corpus lost its shape"
    return min(shared), min(alice_only), min(bob_only)


def test_shared_file_is_indexed_once_and_each_user_finds_only_their_own(
    admin_user: DATestUser, drive: _MockDrive, mock_llm: MockLLMScript
) -> None:
    shared, alice_only, bob_only = _shared_and_own_files(drive)
    setup = _create_drive_template(admin_user)

    # Alice's grant comes from the Drive plugin (scope drive), Bob's from
    # the index (drive.readonly). Both connect with no new sign-in.
    alice = _connect_reader(drive, setup, "alice", _ALICE_DRIVE, _DRIVE)
    reads_after_alice = drive.content_reads(shared)
    bob = _connect_reader(drive, setup, "bob", _BOB_DRIVE, _DRIVE_READONLY)

    alice_files = _pair_files(alice.pair_id)
    bob_files = _pair_files(bob.pair_id)
    assert set(alice_files) == drive.visible_files(_ALICE_DRIVE)
    assert set(bob_files) == drive.visible_files(_BOB_DRIVE)
    assert alice_files[shared] == bob_files[shared]
    # Bob's run took the shared file from Alice's: no second download.
    assert reads_after_alice >= 1
    assert drive.content_reads(shared) == reads_after_alice

    alice_search = _search(mock_llm, alice.user, _file_name(drive, shared))
    bob_search = _search(mock_llm, bob.user, _file_name(drive, shared))
    assert alice_files[shared] in alice_search.document_ids
    assert bob_files[shared] in bob_search.document_ids
    assert alice_search.document_ids <= set(alice_files.values())
    assert bob_search.document_ids <= set(bob_files.values())
    assert alice_search.notices == bob_search.notices == []

    bob_own = _search(mock_llm, bob.user, _file_name(drive, alice_only))
    assert alice_files[alice_only] not in bob_own.document_ids
    alice_own = _search(mock_llm, alice.user, _file_name(drive, bob_only))
    assert bob_files[bob_only] not in alice_own.document_ids


def test_revoked_file_leaves_only_that_users_pair(
    admin_user: DATestUser, drive: _MockDrive, mock_llm: MockLLMScript
) -> None:
    shared, _, _ = _shared_and_own_files(drive)
    setup = _create_drive_template(admin_user)
    alice = _connect_reader(drive, setup, "alice", _ALICE_DRIVE, _DRIVE_READONLY)
    bob = _connect_reader(drive, setup, "bob", _BOB_DRIVE, _DRIVE_READONLY)
    document_id = _pair_files(alice.pair_id)[shared]
    query = _file_name(drive, shared)

    # The owner removes Alice's access in Drive.
    drive.set_access(_ALICE_DRIVE, [shared], "revoked")

    revoked = _search(mock_llm, alice.user, query)
    assert document_id not in revoked.document_ids
    assert RecheckNoticeReason.REVOKED in revoked.reasons()

    # The next search leaves the file out in the query: no notice for it.
    again = _search(mock_llm, alice.user, query)
    assert document_id not in again.document_ids
    assert RecheckNoticeReason.REVOKED not in again.reasons()

    # The revoke task checks Drive again and removes only Alice's row.
    _poll(
        lambda: _pair_files(alice.pair_id),
        lambda files: shared not in files,
        "The revoke task did not remove the file from Alice's pair",
    )
    assert _pair_files(bob.pair_id)[shared] == document_id
    assert _document_exists(document_id)

    bob_search = _search(mock_llm, bob.user, query)
    assert document_id in bob_search.document_ids
    assert bob_search.notices == []


def test_unavailable_drive_hides_the_file_and_changes_nothing(
    admin_user: DATestUser, drive: _MockDrive, mock_llm: MockLLMScript
) -> None:
    _, alice_only, _ = _shared_and_own_files(drive)
    setup = _create_drive_template(admin_user)
    alice = _connect_reader(drive, setup, "alice", _ALICE_DRIVE, _DRIVE_READONLY)
    document_id = _pair_files(alice.pair_id)[alice_only]
    query = _file_name(drive, alice_only)

    drive.set_access(_ALICE_DRIVE, [alice_only], "unavailable")
    hidden = _search(mock_llm, alice.user, query)
    assert document_id not in hidden.document_ids
    assert RecheckNoticeReason.UNKNOWN in hidden.reasons()
    assert RecheckNoticeReason.REVOKED not in hidden.reasons()

    drive.set_access(_ALICE_DRIVE, [alice_only], "granted")
    assert _pair_files(alice.pair_id)[alice_only] == document_id
    shown = _search(mock_llm, alice.user, query)
    assert document_id in shown.document_ids


def test_expired_token_shows_reconnect(
    admin_user: DATestUser, drive: _MockDrive, mock_llm: MockLLMScript
) -> None:
    _, alice_only, _ = _shared_and_own_files(drive)
    setup = _create_drive_template(admin_user)
    alice = _connect_reader(drive, setup, "alice", _ALICE_DRIVE, _DRIVE_READONLY)
    files_before = _pair_files(alice.pair_id)

    # Google refuses the token. The connection row still holds it, so the
    # token source gives the same token again.
    drive.register_token(
        user_token(alice.user), _ALICE_DRIVE, [_DRIVE_READONLY], expired=True
    )
    search = _search(mock_llm, alice.user, _file_name(drive, alice_only))

    assert search.document_ids.isdisjoint(files_before.values())
    assert RecheckNoticeReason.CREDENTIAL_ERROR in search.reasons()
    assert _pair_files(alice.pair_id) == files_before


def _claimed_folders(pair_id: int) -> dict[str, int]:
    """The raw ID of each folder node the pair claims, to its node ID."""
    with get_session_with_current_tenant() as db_session:
        pair = get_connector_credential_pair_from_id(db_session, pair_id)
        assert pair is not None
        rows = (
            db_session.execute(
                select(HierarchyNode.raw_node_id, HierarchyNode.id)
                .join(
                    HierarchyNodeByConnectorCredentialPair,
                    HierarchyNodeByConnectorCredentialPair.hierarchy_node_id
                    == HierarchyNode.id,
                )
                .where(
                    HierarchyNodeByConnectorCredentialPair.connector_id
                    == pair.connector_id,
                    HierarchyNodeByConnectorCredentialPair.credential_id
                    == pair.credential_id,
                    HierarchyNode.node_type == HierarchyNodeType.FOLDER,
                )
            )
            .tuples()
            .all()
        )
    return dict(rows)


def _picker_node_ids(user: DATestUser) -> set[int]:
    response = client.get(
        f"{API_SERVER_URL}/hierarchy-nodes",
        params={"source": DocumentSource.GOOGLE_DRIVE.value},
        headers=user.headers,
    )
    response.raise_for_status()
    return {node["id"] for node in response.json()["nodes"]}


def test_folder_the_user_lost_is_hidden_in_the_folder_picker(
    admin_user: DATestUser, drive: _MockDrive
) -> None:
    setup = _create_drive_template(admin_user)
    alice = _connect_reader(drive, setup, "alice", _ALICE_DRIVE, _DRIVE_READONLY)
    folders = {
        raw_id: node_id
        for raw_id, node_id in _claimed_folders(alice.pair_id).items()
        if (file := drive.file(raw_id)) is not None
        and file["mime_type"] == _FOLDER_MIME
        and not file["is_root"]
    }
    assert folders, "Alice's index has no folder below a root"
    lost_raw_id, lost_node_id = min(folders.items())

    drive.set_access(_ALICE_DRIVE, [lost_raw_id], "revoked")
    shown = _picker_node_ids(alice.user)

    assert lost_node_id not in shown
    assert set(folders.values()) - {lost_node_id} <= shown
    # The revoke task removes the pair's claim on the folder.
    _poll(
        lambda: _claimed_folders(alice.pair_id),
        lambda claimed: lost_raw_id not in claimed,
        "The revoke task did not remove Alice's claim on the folder",
    )


def test_disconnect_deletes_only_that_users_pair(
    admin_user: DATestUser, drive: _MockDrive, mock_llm: MockLLMScript
) -> None:
    shared, alice_only, _ = _shared_and_own_files(drive)
    setup = _create_drive_template(admin_user)
    alice = _connect_reader(drive, setup, "alice", _ALICE_DRIVE, _DRIVE_READONLY)
    bob = _connect_reader(drive, setup, "bob", _BOB_DRIVE, _DRIVE_READONLY)
    alice_files = _pair_files(alice.pair_id)
    shared_name = _file_name(drive, shared)
    # Alice finds the shared file before she disconnects, so the last
    # assertion is not true for a search that finds nothing.
    assert (
        alice_files[shared] in _search(mock_llm, alice.user, shared_name).document_ids
    )

    response = client.delete(
        f"{API_SERVER_URL}/integrations/{setup.integration_id}/connection",
        headers=alice.user.headers,
    )
    response.raise_for_status()

    _poll(
        lambda: _pair_exists(alice.pair_id),
        lambda exists: not exists,
        "Alice's pair was not deleted",
    )
    assert _pair_files(bob.pair_id)[shared] == alice_files[shared]
    assert _document_exists(alice_files[shared])
    # Only Alice's pair held this file.
    assert not _document_exists(alice_files[alice_only])

    search = _search(mock_llm, alice.user, shared_name)
    assert alice_files[shared] not in search.document_ids
    bob_search = _search(mock_llm, bob.user, shared_name)
    assert alice_files[shared] in bob_search.document_ids
