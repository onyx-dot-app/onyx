"""An agent's attached folders and documents are shown only to viewers who can read
them.

Knowledge on an agent only narrows search. A viewer who cannot read a folder or a
document must not get its name, id or link, and an editor who cannot see it must not
remove it by saving the agent.
"""

import os
from collections.abc import Generator
from typing import NamedTuple
from uuid import uuid4

import pytest

from onyx.configs.constants import DocumentSource
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import AccessType, HierarchyNodeType, PersonaSharePermission
from onyx.db.models import HierarchyNode
from onyx.server.features.persona.models import PersonaUpsertRequest
from tests.integration.common_utils.constants import API_SERVER_URL
from tests.integration.common_utils.http_client import client
from tests.integration.common_utils.managers.api_key import APIKeyManager
from tests.integration.common_utils.managers.cc_pair import CCPairManager
from tests.integration.common_utils.managers.document import DocumentManager
from tests.integration.common_utils.managers.user import UserManager
from tests.integration.common_utils.test_models import DATestUser

# The Community Edition does not filter folders by access.
pytestmark = pytest.mark.skipif(
    os.environ.get("RUN_EE_TESTS", "").lower() != "true",
    reason="Knowledge visibility per viewer is enterprise only",
)


class Knowledge(NamedTuple):
    owner: DATestUser
    editor: DATestUser
    readable_node_id: int
    hidden_node_id: int
    hidden_node_name: str
    hidden_node_raw_id: str
    readable_document_id: str
    hidden_document_id: str


@pytest.fixture
def knowledge(reset: None) -> Generator[Knowledge, None, None]:  # noqa: ARG001
    # The first user after the reset is the admin.
    owner = UserManager.create(name="knowledge_owner")
    editor = UserManager.create(name="knowledge_editor")

    tag = uuid4().hex[:8]
    hidden_node_name = f"Layoffs {tag}"
    hidden_node_raw_id = f"hidden_{tag}"
    with get_session_with_current_tenant() as db_session:
        readable_node = HierarchyNode(
            raw_node_id=f"readable_{tag}",
            display_name=f"Readable {tag}",
            source=DocumentSource.GOOGLE_DRIVE,
            node_type=HierarchyNodeType.FOLDER,
            is_public=True,
        )
        hidden_node = HierarchyNode(
            raw_node_id=hidden_node_raw_id,
            display_name=hidden_node_name,
            link=f"https://drive.example.com/{hidden_node_raw_id}",
            source=DocumentSource.GOOGLE_DRIVE,
            node_type=HierarchyNodeType.FOLDER,
            is_public=False,
            external_user_emails=[owner.email],
        )
        db_session.add_all([readable_node, hidden_node])
        db_session.commit()
        readable_node_id = readable_node.id
        hidden_node_id = hidden_node.id

    # A PERSONAL pair opens its documents only to the owner of its credential.
    api_key = APIKeyManager.create(user_performing_action=owner)
    public_pair = CCPairManager.create_from_scratch(
        access_type=AccessType.PUBLIC,
        source=DocumentSource.INGESTION_API,
        user_performing_action=owner,
    )
    personal_pair = CCPairManager.create_from_scratch(
        access_type=AccessType.PERSONAL,
        source=DocumentSource.INGESTION_API,
        user_performing_action=owner,
    )
    readable_document = DocumentManager.seed_doc_with_content(
        cc_pair=public_pair, content="readable document", api_key=api_key
    )
    hidden_document = DocumentManager.seed_doc_with_content(
        cc_pair=personal_pair, content="hidden document", api_key=api_key
    )

    yield Knowledge(
        owner=owner,
        editor=editor,
        readable_node_id=readable_node_id,
        hidden_node_id=hidden_node_id,
        hidden_node_name=hidden_node_name,
        hidden_node_raw_id=hidden_node_raw_id,
        readable_document_id=readable_document.id,
        hidden_document_id=hidden_document.id,
    )

    with get_session_with_current_tenant() as db_session:
        for node_id in (readable_node_id, hidden_node_id):
            node = db_session.get(HierarchyNode, node_id)
            if node is not None:
                db_session.delete(node)
        db_session.commit()


def _upsert_request(
    name: str, hierarchy_node_ids: list[int], document_ids: list[str]
) -> dict:
    return PersonaUpsertRequest(
        name=name,
        description="Agent with attached knowledge",
        document_set_ids=[],
        tool_ids=[],
        is_public=False,
        hierarchy_node_ids=hierarchy_node_ids,
        document_ids=document_ids,
        system_prompt="You are a helpful assistant.",
        task_prompt="",
        datetime_aware=False,
    ).model_dump(mode="json")


def _get_agent(agent_id: int, user: DATestUser) -> dict:
    response = client.get(f"{API_SERVER_URL}/persona/{agent_id}", headers=user.headers)
    response.raise_for_status()
    return response.json()


def _node_ids(agent: dict) -> set[int]:
    return {node["id"] for node in agent["hierarchy_nodes"]}


def _document_ids(agent: dict) -> set[str]:
    return {doc["id"] for doc in agent["attached_documents"]}


def test_viewer_gets_only_readable_knowledge_and_save_keeps_hidden_knowledge(
    knowledge: Knowledge,
) -> None:
    owner, editor = knowledge.owner, knowledge.editor
    all_node_ids = {knowledge.readable_node_id, knowledge.hidden_node_id}
    all_document_ids = {knowledge.readable_document_id, knowledge.hidden_document_id}
    name = f"Knowledge visibility {uuid4().hex[:8]}"
    response = client.post(
        f"{API_SERVER_URL}/persona",
        json=_upsert_request(name, list(all_node_ids), list(all_document_ids)),
        headers=owner.headers,
    )
    response.raise_for_status()
    agent_id = response.json()["id"]

    response = client.patch(
        f"{API_SERVER_URL}/persona/{agent_id}/share",
        json={
            "user_shares": [
                {
                    "user_id": editor.id,
                    "permission": PersonaSharePermission.EDITOR.value,
                }
            ]
        },
        headers=owner.headers,
    )
    response.raise_for_status()

    owner_view = _get_agent(agent_id, owner)
    assert _node_ids(owner_view) == all_node_ids
    assert _document_ids(owner_view) == all_document_ids

    # The editor gets no data of the knowledge they cannot read.
    response = client.get(
        f"{API_SERVER_URL}/persona/{agent_id}", headers=editor.headers
    )
    response.raise_for_status()
    editor_view = response.json()
    assert _node_ids(editor_view) == {knowledge.readable_node_id}
    assert _document_ids(editor_view) == {knowledge.readable_document_id}
    assert knowledge.hidden_node_name not in response.text
    assert knowledge.hidden_node_raw_id not in response.text
    assert knowledge.hidden_document_id not in response.text

    # The editor saves with the ids they were shown, as the agent editor does.
    response = client.patch(
        f"{API_SERVER_URL}/persona/{agent_id}",
        json=_upsert_request(
            name, list(_node_ids(editor_view)), list(_document_ids(editor_view))
        ),
        headers=editor.headers,
    )
    response.raise_for_status()
    assert _node_ids(response.json()) == {knowledge.readable_node_id}
    assert _document_ids(response.json()) == {knowledge.readable_document_id}

    owner_view = _get_agent(agent_id, owner)
    assert _node_ids(owner_view) == all_node_ids
    assert _document_ids(owner_view) == all_document_ids

    # The editor can still remove the knowledge they can read.
    response = client.patch(
        f"{API_SERVER_URL}/persona/{agent_id}",
        json=_upsert_request(name, [], []),
        headers=editor.headers,
    )
    response.raise_for_status()
    owner_view = _get_agent(agent_id, owner)
    assert _node_ids(owner_view) == {knowledge.hidden_node_id}
    assert _document_ids(owner_view) == {knowledge.hidden_document_id}
