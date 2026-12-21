"""An agent's attached hierarchy nodes are shown only to viewers who can read them.

A node in an agent's knowledge only narrows search. A viewer who cannot read the
node must not get its name, raw id or link, and an editor who cannot see it must
not remove it by saving the agent.
"""

from collections.abc import Generator
from typing import NamedTuple
from uuid import uuid4

import pytest

from onyx.configs.constants import DocumentSource
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import HierarchyNodeType, PersonaSharePermission
from onyx.db.models import HierarchyNode
from onyx.server.features.persona.models import PersonaUpsertRequest
from tests.integration.common_utils.constants import API_SERVER_URL
from tests.integration.common_utils.http_client import client
from tests.integration.common_utils.test_models import DATestUser


class AttachedNodes(NamedTuple):
    readable_id: int
    hidden_id: int
    hidden_name: str
    hidden_raw_id: str


@pytest.fixture
def attached_nodes(admin_user: DATestUser) -> Generator[AttachedNodes, None, None]:
    tag = uuid4().hex[:8]
    readable = HierarchyNode(
        raw_node_id=f"readable_{tag}",
        display_name=f"Readable {tag}",
        source=DocumentSource.GOOGLE_DRIVE,
        node_type=HierarchyNodeType.FOLDER,
        is_public=True,
    )
    hidden = HierarchyNode(
        raw_node_id=f"hidden_{tag}",
        display_name=f"Layoffs {tag}",
        link=f"https://drive.example.com/hidden_{tag}",
        source=DocumentSource.GOOGLE_DRIVE,
        node_type=HierarchyNodeType.FOLDER,
        is_public=False,
        external_user_emails=[admin_user.email],
    )
    with get_session_with_current_tenant() as db_session:
        db_session.add_all([readable, hidden])
        db_session.commit()
        nodes = AttachedNodes(
            readable_id=readable.id,
            hidden_id=hidden.id,
            hidden_name=hidden.display_name,
            hidden_raw_id=hidden.raw_node_id,
        )

    yield nodes

    with get_session_with_current_tenant() as db_session:
        for node_id in (nodes.readable_id, nodes.hidden_id):
            node = db_session.get(HierarchyNode, node_id)
            if node is not None:
                db_session.delete(node)
        db_session.commit()


def _upsert_request(name: str, hierarchy_node_ids: list[int]) -> dict:
    return PersonaUpsertRequest(
        name=name,
        description="Agent with attached folders",
        document_set_ids=[],
        tool_ids=[],
        is_public=False,
        hierarchy_node_ids=hierarchy_node_ids,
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


def test_viewer_gets_only_readable_nodes_and_save_keeps_hidden_nodes(
    admin_user: DATestUser,
    basic_user: DATestUser,
    attached_nodes: AttachedNodes,
) -> None:
    name = f"Folder visibility {uuid4().hex[:8]}"
    response = client.post(
        f"{API_SERVER_URL}/persona",
        json=_upsert_request(
            name, [attached_nodes.readable_id, attached_nodes.hidden_id]
        ),
        headers=admin_user.headers,
    )
    response.raise_for_status()
    agent_id = response.json()["id"]

    try:
        response = client.patch(
            f"{API_SERVER_URL}/persona/{agent_id}/share",
            json={
                "user_shares": [
                    {
                        "user_id": basic_user.id,
                        "permission": PersonaSharePermission.EDITOR.value,
                    }
                ]
            },
            headers=admin_user.headers,
        )
        response.raise_for_status()

        assert _node_ids(_get_agent(agent_id, admin_user)) == {
            attached_nodes.readable_id,
            attached_nodes.hidden_id,
        }

        # The viewer gets no data of the node they cannot read.
        response = client.get(
            f"{API_SERVER_URL}/persona/{agent_id}", headers=basic_user.headers
        )
        response.raise_for_status()
        assert _node_ids(response.json()) == {attached_nodes.readable_id}
        assert attached_nodes.hidden_name not in response.text
        assert attached_nodes.hidden_raw_id not in response.text

        # The editor saves with the node ids they were shown, as the agent editor does.
        response = client.patch(
            f"{API_SERVER_URL}/persona/{agent_id}",
            json=_upsert_request(name, [attached_nodes.readable_id]),
            headers=basic_user.headers,
        )
        response.raise_for_status()
        assert _node_ids(response.json()) == {attached_nodes.readable_id}

        assert _node_ids(_get_agent(agent_id, admin_user)) == {
            attached_nodes.readable_id,
            attached_nodes.hidden_id,
        }

        # The editor can still remove a node they can read.
        response = client.patch(
            f"{API_SERVER_URL}/persona/{agent_id}",
            json=_upsert_request(name, []),
            headers=basic_user.headers,
        )
        response.raise_for_status()
        assert _node_ids(_get_agent(agent_id, admin_user)) == {attached_nodes.hidden_id}
    finally:
        client.delete(
            f"{API_SERVER_URL}/persona/{agent_id}", headers=admin_user.headers
        ).raise_for_status()
