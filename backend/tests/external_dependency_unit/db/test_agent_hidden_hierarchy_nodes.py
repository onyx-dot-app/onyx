"""An agent's attached hierarchy nodes are shown only to users who can read them,
and an editor's save keeps the attached nodes the editor cannot see."""

from collections.abc import Generator
from typing import NamedTuple
from uuid import uuid4

import pytest
from sqlalchemy.orm import Session

from onyx.configs.constants import DocumentSource
from onyx.db.enums import HierarchyNodeType, PersonaSharePermission
from onyx.db.models import HierarchyNode, Persona, User
from onyx.db.persona import filter_snapshot_hierarchy_nodes_for_user, upsert_persona
from onyx.server.features.persona.models import PersonaSnapshot
from onyx.utils.variable_functionality import (
    fetch_versioned_implementation,
    global_version,
)
from tests.external_dependency_unit.conftest import create_test_user
from tests.external_dependency_unit.db.agent_sharing_helpers import (
    create_test_persona,
    share_persona_with_user,
)


class AgentSetup(NamedTuple):
    owner: User
    editor: User
    persona: Persona
    readable: HierarchyNode
    hidden: HierarchyNode


@pytest.fixture
def agent_setup(
    db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> Generator[AgentSetup, None, None]:
    fetch_versioned_implementation.cache_clear()
    monkeypatch.setattr(global_version, "is_ee_version", lambda: True)

    owner = create_test_user(db_session, "owner")
    editor = create_test_user(db_session, "editor")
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
        display_name=f"Hidden {tag}",
        source=DocumentSource.GOOGLE_DRIVE,
        node_type=HierarchyNodeType.FOLDER,
        is_public=False,
        external_user_emails=[owner.email],
    )
    db_session.add_all([readable, hidden])
    persona = create_test_persona(db_session, owner)
    persona.hierarchy_nodes = [readable, hidden]
    db_session.commit()
    share_persona_with_user(db_session, persona, editor, PersonaSharePermission.EDITOR)

    yield AgentSetup(owner, editor, persona, readable, hidden)

    db_session.rollback()
    db_session.delete(readable)
    db_session.delete(hidden)
    db_session.commit()
    fetch_versioned_implementation.cache_clear()


def _visible_node_ids(db_session: Session, persona: Persona, user: User) -> set[int]:
    snapshot = PersonaSnapshot.from_model(persona)
    filter_snapshot_hierarchy_nodes_for_user([snapshot], user, db_session)
    return {node.id for node in snapshot.hierarchy_nodes}


def _save_nodes(
    db_session: Session, persona: Persona, user: User, node_ids: list[int]
) -> Persona:
    updated = upsert_persona(
        persona_id=persona.id,
        user=user,
        name=persona.name,
        description=persona.description,
        starter_messages=None,
        system_prompt=None,
        task_prompt=None,
        datetime_aware=None,
        is_public=persona.is_public,
        db_session=db_session,
        hierarchy_node_ids=node_ids,
    )
    db_session.commit()
    return updated


def test_snapshot_shows_each_user_only_readable_nodes(
    db_session: Session, agent_setup: AgentSetup
) -> None:
    setup = agent_setup
    assert _visible_node_ids(db_session, setup.persona, setup.owner) == {
        setup.readable.id,
        setup.hidden.id,
    }
    assert _visible_node_ids(db_session, setup.persona, setup.editor) == {
        setup.readable.id
    }


def test_editor_save_keeps_nodes_the_editor_cannot_read(
    db_session: Session, agent_setup: AgentSetup
) -> None:
    setup = agent_setup
    visible_ids = _visible_node_ids(db_session, setup.persona, setup.editor)

    updated = _save_nodes(db_session, setup.persona, setup.editor, list(visible_ids))
    assert {node.id for node in updated.hierarchy_nodes} == {
        setup.readable.id,
        setup.hidden.id,
    }

    updated = _save_nodes(db_session, setup.persona, setup.editor, [])
    assert {node.id for node in updated.hierarchy_nodes} == {setup.hidden.id}


def test_owner_save_can_remove_any_node(
    db_session: Session, agent_setup: AgentSetup
) -> None:
    setup = agent_setup
    updated = _save_nodes(db_session, setup.persona, setup.owner, [])
    assert updated.hierarchy_nodes == []
