"""GET /chat/sessions/{chat_session_id}/files/{file_id} serves a chat's
attachments, project files and agent files to the chat's owner (also with a
read:chat token) and to an explicit holder of read:mcp_chat_files, only the
attachments to a reader of a publicly shared chat, and nothing to anyone
else."""

import io
from collections.abc import Generator
from uuid import UUID

import httpx
import pytest

from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import ChatSessionSharedStatus, Permission
from onyx.db.models import ChatSession
from onyx.file_store.models import FileDescriptor
from tests.integration.common_utils.constants import API_SERVER_URL
from tests.integration.common_utils.http_client import client
from tests.integration.common_utils.managers.api_key import APIKeyManager
from tests.integration.common_utils.managers.chat import ChatSessionManager
from tests.integration.common_utils.managers.file import FileManager
from tests.integration.common_utils.managers.llm_provider import LLMProviderManager
from tests.integration.common_utils.managers.pat import PATManager
from tests.integration.common_utils.managers.persona import PersonaManager
from tests.integration.common_utils.managers.project import ProjectManager
from tests.integration.common_utils.managers.user import UserManager
from tests.integration.common_utils.managers.user_group import UserGroupManager
from tests.integration.common_utils.reset import reset_all
from tests.integration.common_utils.test_models import DATestUser


def _fetch(
    chat_session_id: UUID, file_id: str, headers: dict[str, str]
) -> httpx.Response:
    return client.get(
        f"{API_SERVER_URL}/chat/sessions/{chat_session_id}/files/{file_id}",
        headers=headers,
    )


def _upload(name: str, content: bytes, owner: DATestUser) -> tuple[FileDescriptor, str]:
    """The uploaded file's descriptor and its user file ID."""
    descriptors, error = FileManager.upload_files(
        files=[(name, io.BytesIO(content))], user_performing_action=owner
    )
    assert not error
    user_file_id = descriptors[0].get("user_file_id")
    assert user_file_id is not None
    return descriptors[0], user_file_id


@pytest.fixture
def _reset_before_and_after() -> Generator[None, None, None]:
    reset_all()
    yield
    reset_all()


def test_chat_session_files_are_served_to_chat_readers_and_scoped_keys(
    _reset_before_and_after: None,
) -> None:
    admin = UserManager.create(name="admin_user")
    LLMProviderManager.create(user_performing_action=admin)
    owner = UserManager.create(name="chat_owner")
    other_user = UserManager.create(name="other_user")

    project = ProjectManager.create(name="Files", user_performing_action=owner)
    project_file = ProjectManager.upload_files(
        project.id, [("plan.txt", b"project plan")], owner
    ).user_files[0]
    _, agent_file_id = _upload("agent.txt", b"agent notes", owner)
    # A private agent that the owner can use through a group.
    agent_users = UserGroupManager.create(
        admin, name="agent-users", user_ids=[owner.id]
    )
    agent = PersonaManager.create(
        name="Files agent",
        description="An agent with a file",
        user_file_ids=[agent_file_id],
        is_public=False,
        groups=[agent_users.id],
        user_performing_action=admin,
    )
    chat_session = ChatSessionManager.create(
        user_performing_action=owner, persona_id=agent.id, project_id=project.id
    )
    attachment, attachment_user_file_id = _upload("notes.txt", b"chat notes", owner)
    response = ChatSessionManager.send_message(
        chat_session_id=chat_session.id,
        message="Summarize my notes.",
        user_performing_action=owner,
        file_descriptors=[attachment],
    )
    assert response.error is None
    other_chat = ChatSessionManager.create(user_performing_action=owner)
    unrelated_file, unrelated_user_file_id = _upload(
        "other.txt", b"not this chat's", owner
    )

    reader_group = UserGroupManager.create(admin, name="chat-file-readers")
    UserGroupManager.set_permissions(
        reader_group, [Permission.READ_MCP_CHAT_FILES.value], admin
    ).raise_for_status()
    reader_key = APIKeyManager.create(
        admin, name="chat-file-reader", group_ids=[reader_group.id]
    )
    plain_group = UserGroupManager.create(admin, name="plain")
    plain_key = APIKeyManager.create(admin, name="plain", group_ids=[plain_group.id])
    owner_pat = PATManager.create(
        name="owner", expiration_days=None, user_performing_action=owner
    )
    assert owner_pat.token is not None
    owner_pat_headers = PATManager.get_auth_headers(owner_pat.token)
    read_chat_pat = PATManager.create(
        name="owner-read-chat",
        expiration_days=None,
        user_performing_action=owner,
        scopes=[Permission.READ_CHAT],
    )
    assert read_chat_pat.token is not None
    read_chat_headers = PATManager.get_auth_headers(read_chat_pat.token)

    # Each file by its user file ID, and the attachment by its stored ID too.
    session_files = {
        attachment_user_file_id: b"chat notes",
        attachment["id"]: b"chat notes",
        str(project_file.id): b"project plan",
        agent_file_id: b"agent notes",
    }
    for file_id, content in session_files.items():
        for headers in (owner_pat_headers, read_chat_headers, reader_key.headers):
            served = _fetch(chat_session.id, file_id, headers)
            assert served.status_code == 200, file_id
            assert served.content == content
        # Admin rights do not include read:mcp_chat_files.
        for headers in (plain_key.headers, other_user.headers, admin.headers):
            assert _fetch(chat_session.id, file_id, headers).status_code == 404
        # The file is not a file of the other chat.
        assert _fetch(other_chat.id, file_id, reader_key.headers).status_code == 404
    for file_id in (unrelated_file["id"], unrelated_user_file_id):
        assert _fetch(chat_session.id, file_id, reader_key.headers).status_code == 404

    # A reader of a publicly shared chat gets only its attachments.
    with get_session_with_current_tenant() as db_session:
        shared = db_session.get(ChatSession, chat_session.id)
        assert shared is not None
        shared.shared_status = ChatSessionSharedStatus.PUBLIC
        db_session.commit()
    for file_id, content in session_files.items():
        served = _fetch(chat_session.id, file_id, other_user.headers)
        if content == b"chat notes":
            assert served.status_code == 200
            assert served.content == content
        else:
            assert served.status_code == 404, file_id
