"""Regression coverage for the persona ownership lifecycle: user deletion and
deactivation both orphan every owned persona without soft-deleting any, and
self-removal from the share list works for everyone except the owner."""

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from onyx.configs.constants import NotificationType
from onyx.db.enums import PersonaSharePermission, PluginInstallationPolicy
from onyx.db.models import Notification, Persona, Persona__User, User
from onyx.db.persona import remove_user_from_persona_shares, update_persona_shared
from onyx.db.persona_sharing import persona_ownership_is_vacant
from onyx.db.user_preferences import activate_user, deactivate_user
from onyx.db.users import delete_user_from_db
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from tests.external_dependency_unit.conftest import create_test_user
from tests.external_dependency_unit.db.agent_sharing_helpers import (
    create_test_persona,
    create_test_user_group,
    share_persona_with_group,
    share_persona_with_user,
)


def test_user_deletion_orphans_all_owned_personas(db_session: Session) -> None:
    owner = create_test_user(db_session, "owner")
    viewer = create_test_user(db_session, "viewer")
    private_persona = create_test_persona(db_session, owner)
    shared_persona = create_test_persona(db_session, owner)
    public_persona = create_test_persona(db_session, owner, is_public=True)
    share_persona_with_user(
        db_session, shared_persona, viewer, PersonaSharePermission.VIEWER
    )

    delete_user_from_db(owner, db_session)

    # A private persona survives too: the admin flow deactivates before it
    # deletes, so ownership is already gone by then and only admins can reach it
    for persona_id in (private_persona.id, shared_persona.id, public_persona.id):
        persona = db_session.get(Persona, persona_id)
        assert persona is not None
        assert not persona.deleted
        assert persona.user_id is None
        assert persona_ownership_is_vacant(persona)


def test_deactivation_orphans_all_owned_personas(db_session: Session) -> None:
    owner = create_test_user(db_session, "owner")
    viewer = create_test_user(db_session, "viewer")
    private_persona = create_test_persona(db_session, owner)
    shared_persona = create_test_persona(db_session, owner)
    share_persona_with_user(
        db_session, shared_persona, viewer, PersonaSharePermission.VIEWER
    )

    deactivate_user(owner, db_session)
    db_session.refresh(private_persona)
    db_session.refresh(shared_persona)

    # Nothing is soft-deleted so admins can still transfer or delete a private
    # agent. Ownership does not come back on reactivation.
    for persona in (private_persona, shared_persona):
        assert persona.user_id is None
        assert not persona.deleted
        assert persona_ownership_is_vacant(persona)

    activate_user(owner, db_session)
    db_session.refresh(private_persona)
    assert private_persona.user_id is None
    assert persona_ownership_is_vacant(private_persona)


def test_self_removal_for_shared_user(db_session: Session) -> None:
    owner = create_test_user(db_session, "owner")
    viewer = create_test_user(db_session, "viewer")
    persona = create_test_persona(db_session, owner)
    share_persona_with_user(db_session, persona, viewer, PersonaSharePermission.VIEWER)

    remove_user_from_persona_shares(
        persona_id=persona.id, user=viewer, db_session=db_session
    )
    db_session.refresh(persona)
    assert all(share.user_id != viewer.id for share in persona.user_shares)


def test_owner_cannot_self_remove(db_session: Session) -> None:
    owner = create_test_user(db_session, "owner")
    persona = create_test_persona(db_session, owner)

    with pytest.raises(ValueError):
        remove_user_from_persona_shares(
            persona_id=persona.id, user=owner, db_session=db_session
        )


def test_self_removal_without_share_row_errors(db_session: Session) -> None:
    owner = create_test_user(db_session, "owner")
    stranger = create_test_user(db_session, "stranger")
    persona = create_test_persona(db_session, owner)

    with pytest.raises(ValueError):
        remove_user_from_persona_shares(
            persona_id=persona.id, user=stranger, db_session=db_session
        )


def test_share_update_filters_owner_silently(db_session: Session) -> None:
    """A stale dialog may include the (new) owner in its share list; the save
    must succeed with the owner dropped rather than erroring."""
    owner = create_test_user(db_session, "owner")
    editor = create_test_user(db_session, "editor")
    persona = create_test_persona(db_session, owner)
    share_persona_with_user(db_session, persona, editor, PersonaSharePermission.EDITOR)

    update_persona_shared(
        persona_id=persona.id,
        user=editor,
        db_session=db_session,
        user_ids=None,
        user_shares={
            owner.id: PersonaSharePermission.EDITOR,
            editor.id: PersonaSharePermission.EDITOR,
        },
    )
    db_session.refresh(persona)
    assert all(share.user_id != owner.id for share in persona.user_shares)
    assert any(share.user_id == editor.id for share in persona.user_shares)


def test_share_update_denied_for_viewer(db_session: Session) -> None:
    owner = create_test_user(db_session, "owner")
    viewer = create_test_user(db_session, "viewer")
    other = create_test_user(db_session, "other")
    persona = create_test_persona(db_session, owner)
    share_persona_with_user(db_session, persona, viewer, PersonaSharePermission.VIEWER)

    with pytest.raises(OnyxError):
        update_persona_shared(
            persona_id=persona.id,
            user=viewer,
            db_session=db_session,
            user_ids=None,
            user_shares={other.id: PersonaSharePermission.VIEWER},
        )


def test_share_update_allowed_for_editor_and_preserves_flags(
    db_session: Session,
) -> None:
    """Editors can manage sharing; doing so must not touch installation_policy
    (ENG-4179)."""
    owner = create_test_user(db_session, "owner")
    editor = create_test_user(db_session, "editor")
    new_viewer = create_test_user(db_session, "newviewer")
    persona = create_test_persona(db_session, owner)
    persona.installation_policy = PluginInstallationPolicy.REQUIRED
    db_session.commit()
    share_persona_with_user(db_session, persona, editor, PersonaSharePermission.EDITOR)

    update_persona_shared(
        persona_id=persona.id,
        user=editor,
        db_session=db_session,
        user_ids=None,
        user_shares={
            editor.id: PersonaSharePermission.EDITOR,
            new_viewer.id: PersonaSharePermission.VIEWER,
        },
    )
    db_session.refresh(persona)
    assert persona.installation_policy == PluginInstallationPolicy.REQUIRED
    assert any(share.user_id == new_viewer.id for share in persona.user_shares)


def test_editor_cannot_flip_public_visibility(db_session: Session) -> None:
    """EDITOR-level sharees may edit shares but not make a private agent
    public; only the owner/admin can flip org-wide visibility."""
    owner = create_test_user(db_session, "owner")
    editor = create_test_user(db_session, "editor")
    persona = create_test_persona(db_session, owner)
    share_persona_with_user(db_session, persona, editor, PersonaSharePermission.EDITOR)
    assert not persona.is_public

    update_persona_shared(
        persona_id=persona.id,
        user=editor,
        db_session=db_session,
        user_ids=None,
        is_public=True,
        public_permission=PersonaSharePermission.EDITOR,
    )
    db_session.refresh(persona)
    assert not persona.is_public

    update_persona_shared(
        persona_id=persona.id,
        user=owner,
        db_session=db_session,
        user_ids=None,
        is_public=True,
    )
    db_session.refresh(persona)
    assert persona.is_public


def _share_notifications(db_session: Session, users: list[User]) -> list[Notification]:
    return list(
        db_session.scalars(
            select(Notification).where(
                Notification.user_id.in_([user.id for user in users]),
                Notification.notif_type == NotificationType.PERSONA_SHARED,
            )
        )
    )


@pytest.mark.usefixtures("enable_ee")
def test_share_notifies_new_people_in_one_statement(
    db_session: Session, executed_sql: list[str]
) -> None:
    """Not the person who shares, and not a person who already has access."""
    owner = create_test_user(db_session, "owner")
    editor = create_test_user(db_session, "editor")
    known = create_test_user(db_session, "known")
    new_people = [create_test_user(db_session, f"new{i}") for i in range(5)]
    persona = create_test_persona(db_session, owner)
    share_persona_with_user(db_session, persona, known, PersonaSharePermission.VIEWER)
    group = create_test_user_group(db_session, [editor])
    share_persona_with_group(db_session, persona, group, PersonaSharePermission.EDITOR)
    executed_sql.clear()

    update_persona_shared(
        persona_id=persona.id,
        user=editor,
        db_session=db_session,
        user_ids=None,
        user_shares={
            user.id: PersonaSharePermission.VIEWER
            for user in [editor, known, *new_people]
        },
    )

    assert sum("INSERT INTO notification" in sql for sql in executed_sql) == 1
    notifications = _share_notifications(
        db_session, [owner, editor, known, *new_people]
    )
    assert {n.user_id for n in notifications} == {user.id for user in new_people}
    for notification in notifications:
        assert notification.title == "A new agent was shared with you!"
        assert notification.additional_data == {"persona_id": persona.id}
        assert not notification.dismissed


@pytest.mark.usefixtures("enable_ee")
def test_refused_group_share_saves_no_user_share(db_session: Session) -> None:
    """The group check runs after the user shares are written, so nothing before
    it may commit."""
    owner = create_test_user(db_session, "owner")
    editor = create_test_user(db_session, "editor")
    new_viewer = create_test_user(db_session, "newviewer")
    persona = create_test_persona(db_session, owner)
    share_persona_with_user(db_session, persona, editor, PersonaSharePermission.EDITOR)
    group = create_test_user_group(db_session, [owner])

    with pytest.raises(OnyxError) as error:
        update_persona_shared(
            persona_id=persona.id,
            user=editor,
            db_session=db_session,
            user_ids=None,
            user_shares={
                editor.id: PersonaSharePermission.EDITOR,
                new_viewer.id: PersonaSharePermission.VIEWER,
            },
            group_shares={group.id: PersonaSharePermission.VIEWER},
        )
    assert error.value.error_code == OnyxErrorCode.INSUFFICIENT_PERMISSIONS
    db_session.rollback()

    assert not _share_notifications(db_session, [new_viewer])
    assert set(
        db_session.scalars(
            select(Persona__User.user_id).where(Persona__User.persona_id == persona.id)
        )
    ) == {editor.id}
