"""An agent's attached folders and documents are shown only to users who can read
them, and an editor's save keeps the attached knowledge the editor cannot see."""

from collections.abc import Generator
from typing import NamedTuple
from uuid import uuid4

import pytest
from sqlalchemy.orm import Session

from onyx.configs.constants import DocumentSource
from onyx.db.enums import AccessType, HierarchyNodeType, PersonaSharePermission
from onyx.db.models import (
    Document,
    DocumentByConnectorCredentialPair,
    HierarchyNode,
    Persona,
    User,
)
from onyx.db.persona import filter_snapshot_knowledge_for_user, upsert_persona
from onyx.kg.models import KGStage
from onyx.server.features.persona.models import PersonaSnapshot
from onyx.utils.variable_functionality import (
    fetch_versioned_implementation,
    global_version,
)
from tests.external_dependency_unit.conftest import (
    create_processing_user_file,
    create_test_user,
)
from tests.external_dependency_unit.db.agent_sharing_helpers import (
    create_test_persona,
    share_persona_with_user,
)
from tests.external_dependency_unit.indexing_helpers import (
    cleanup_cc_pair,
    make_cc_pair,
)


class AgentSetup(NamedTuple):
    owner: User
    editor: User
    persona: Persona
    readable_node_id: int
    hidden_node_id: int
    readable_document_id: str
    hidden_document_id: str


def _synced_document(
    db_session: Session, connector_id: int, credential_id: int, email: str | None
) -> Document:
    document = Document(
        id=f"agent_knowledge_{uuid4().hex[:8]}",
        semantic_id="Agent knowledge document",
        is_public=email is None,
        external_user_emails=[email] if email else [],
        kg_stage=KGStage.NOT_STARTED,
    )
    db_session.add(document)
    db_session.flush()
    db_session.add(
        DocumentByConnectorCredentialPair(
            id=document.id,
            connector_id=connector_id,
            credential_id=credential_id,
            has_been_indexed=True,
        )
    )
    return document


@pytest.fixture
def agent_setup(
    db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> Generator[AgentSetup, None, None]:
    fetch_versioned_implementation.cache_clear()
    monkeypatch.setattr(global_version, "is_ee_version", lambda: True)

    owner = create_test_user(db_session, "owner")
    editor = create_test_user(db_session, "editor")
    tag = uuid4().hex[:8]
    readable_node = HierarchyNode(
        raw_node_id=f"readable_{tag}",
        display_name=f"Readable {tag}",
        source=DocumentSource.GOOGLE_DRIVE,
        node_type=HierarchyNodeType.FOLDER,
        is_public=True,
    )
    hidden_node = HierarchyNode(
        raw_node_id=f"hidden_{tag}",
        display_name=f"Hidden {tag}",
        source=DocumentSource.GOOGLE_DRIVE,
        node_type=HierarchyNodeType.FOLDER,
        is_public=False,
        external_user_emails=[owner.email],
    )
    db_session.add_all([readable_node, hidden_node])

    # Documents of a perm-synced pair are readable through their own ACL only.
    pair = make_cc_pair(db_session, source=DocumentSource.GOOGLE_DRIVE)
    pair.access_type = AccessType.SYNC
    readable_document = _synced_document(
        db_session, pair.connector_id, pair.credential_id, None
    )
    hidden_document = _synced_document(
        db_session, pair.connector_id, pair.credential_id, owner.email
    )

    persona = create_test_persona(db_session, owner)
    persona.hierarchy_nodes = [readable_node, hidden_node]
    persona.attached_documents = [readable_document, hidden_document]
    db_session.commit()
    share_persona_with_user(db_session, persona, editor, PersonaSharePermission.EDITOR)

    yield AgentSetup(
        owner=owner,
        editor=editor,
        persona=persona,
        readable_node_id=readable_node.id,
        hidden_node_id=hidden_node.id,
        readable_document_id=readable_document.id,
        hidden_document_id=hidden_document.id,
    )

    db_session.rollback()
    db_session.delete(readable_node)
    db_session.delete(hidden_node)
    db_session.commit()
    cleanup_cc_pair(db_session, pair)
    fetch_versioned_implementation.cache_clear()


def _visible(
    db_session: Session, persona: Persona, user: User
) -> tuple[set[int], set[str]]:
    snapshot = PersonaSnapshot.from_model(persona)
    filter_snapshot_knowledge_for_user([snapshot], user, db_session)
    return (
        {node.id for node in snapshot.hierarchy_nodes},
        {doc.id for doc in snapshot.attached_documents},
    )


def _save(
    db_session: Session,
    persona: Persona,
    user: User,
    node_ids: list[int],
    document_ids: list[str],
) -> tuple[set[int], set[str]]:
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
        document_ids=document_ids,
    )
    db_session.commit()
    return (
        {node.id for node in updated.hierarchy_nodes},
        {doc.id for doc in updated.attached_documents},
    )


def test_snapshot_shows_each_user_only_readable_knowledge(
    db_session: Session, agent_setup: AgentSetup
) -> None:
    setup = agent_setup
    assert _visible(db_session, setup.persona, setup.owner) == (
        {setup.readable_node_id, setup.hidden_node_id},
        {setup.readable_document_id, setup.hidden_document_id},
    )
    assert _visible(db_session, setup.persona, setup.editor) == (
        {setup.readable_node_id},
        {setup.readable_document_id},
    )


def test_snapshot_hides_the_unreadable_folder_of_a_readable_document(
    db_session: Session, agent_setup: AgentSetup
) -> None:
    setup = agent_setup
    readable = db_session.get(Document, setup.readable_document_id)
    assert readable is not None
    readable.parent_hierarchy_node_id = setup.hidden_node_id
    db_session.flush()

    def parent_ids(user: User) -> dict[str, int | None]:
        snapshot = PersonaSnapshot.from_model(setup.persona)
        filter_snapshot_knowledge_for_user([snapshot], user, db_session)
        return {doc.id: doc.parent_id for doc in snapshot.attached_documents}

    assert parent_ids(setup.owner)[setup.readable_document_id] == setup.hidden_node_id
    assert parent_ids(setup.editor) == {setup.readable_document_id: None}


def test_editor_save_keeps_knowledge_the_editor_cannot_read(
    db_session: Session, agent_setup: AgentSetup
) -> None:
    setup = agent_setup
    visible_node_ids, visible_document_ids = _visible(
        db_session, setup.persona, setup.editor
    )

    assert _save(
        db_session,
        setup.persona,
        setup.editor,
        list(visible_node_ids),
        list(visible_document_ids),
    ) == (
        {setup.readable_node_id, setup.hidden_node_id},
        {setup.readable_document_id, setup.hidden_document_id},
    )

    assert _save(db_session, setup.persona, setup.editor, [], []) == (
        {setup.hidden_node_id},
        {setup.hidden_document_id},
    )


def test_owner_save_can_remove_any_knowledge(
    db_session: Session, agent_setup: AgentSetup
) -> None:
    setup = agent_setup
    assert _save(db_session, setup.persona, setup.owner, [], []) == (set(), set())


def test_a_create_that_recycles_a_deleted_agent_keeps_none_of_its_knowledge(
    db_session: Session, agent_setup: AgentSetup
) -> None:
    setup = agent_setup
    setup.persona.deleted = True
    db_session.commit()

    recycled = upsert_persona(
        persona_id=None,
        user=setup.owner,
        name=setup.persona.name,
        description="",
        starter_messages=None,
        system_prompt=None,
        task_prompt=None,
        datetime_aware=None,
        is_public=False,
        db_session=db_session,
    )
    db_session.commit()

    assert recycled.id == setup.persona.id
    assert recycled.hierarchy_nodes == []
    assert recycled.attached_documents == []


def test_a_recycled_agent_does_not_exempt_its_old_folders_from_the_access_check(
    db_session: Session, agent_setup: AgentSetup
) -> None:
    """A create that recycles a deleted agent starts with no knowledge, so a
    folder that the deleted agent had is a new attachment: the creator must
    be able to read it."""
    setup = agent_setup
    setup.persona.deleted = True
    hidden_node = db_session.get(HierarchyNode, setup.hidden_node_id)
    assert hidden_node is not None
    # The owner loses read access to the folder after the agent is deleted.
    hidden_node.external_user_emails = []
    db_session.commit()

    with pytest.raises(ValueError, match="hierarchy nodes you don't have access"):
        upsert_persona(
            persona_id=None,
            user=setup.owner,
            name=setup.persona.name,
            description="",
            starter_messages=None,
            system_prompt=None,
            task_prompt=None,
            datetime_aware=None,
            is_public=False,
            db_session=db_session,
            hierarchy_node_ids=[setup.hidden_node_id],
        )
    db_session.rollback()


def test_a_recycled_agent_does_not_inherit_another_users_file(
    db_session: Session, agent_setup: AgentSetup
) -> None:
    """A create that omits user_file_ids still starts with no files when it
    recycles a deleted agent: the editor's file of the deleted agent does not
    pass to the creator, and it is marked for the persona sync."""
    setup = agent_setup
    editor_file = create_processing_user_file(db_session, setup.editor.id)
    setup.persona.user_files = [editor_file]
    setup.persona.deleted = True
    db_session.commit()
    editor_file.needs_persona_sync = False
    db_session.commit()

    try:
        recycled = upsert_persona(
            persona_id=None,
            user=setup.owner,
            name=setup.persona.name,
            description="",
            starter_messages=None,
            system_prompt=None,
            task_prompt=None,
            datetime_aware=None,
            is_public=False,
            db_session=db_session,
        )
        db_session.commit()

        assert recycled.id == setup.persona.id
        assert recycled.user_files == []
        db_session.refresh(editor_file)
        assert editor_file.needs_persona_sync
    finally:
        db_session.rollback()
        setup.persona.user_files = []
        db_session.delete(editor_file)
        db_session.commit()
