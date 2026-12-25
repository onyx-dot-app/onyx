"""The admin agent list agrees with the full snapshots, and does not read the
people an agent is shared with."""

from typing import Any

from sqlalchemy import event
from sqlalchemy.orm import Session

from onyx.db.enums import PersonaSharePermission, PersonaSharingStatus
from onyx.db.models import Persona__User, User
from onyx.db.persona import get_admin_agent_list, get_persona_snapshots_for_user
from tests.external_dependency_unit.conftest import (
    create_test_user,
)
from tests.external_dependency_unit.db.agent_sharing_helpers import (
    create_test_persona,
    create_test_user_group,
    share_persona_with_group,
    share_persona_with_user,
)

VIEWER = PersonaSharePermission.VIEWER
EDITOR = PersonaSharePermission.EDITOR


def test_list_matches_the_full_snapshots(db_session: Session) -> None:
    admin = create_test_user(db_session, "agent_list_admin", is_admin=True)
    owner = create_test_user(db_session, "agent_list_owner")
    member = create_test_user(db_session, "agent_list_member")
    group = create_test_user_group(db_session, members=[member])

    private = create_test_persona(db_session, owner)
    public = create_test_persona(db_session, owner, is_public=True, is_listed=False)
    to_user = create_test_persona(db_session, owner)
    share_persona_with_user(db_session, to_user, member, EDITOR)
    to_group = create_test_persona(db_session, owner)
    share_persona_with_group(db_session, to_group, group, VIEWER)
    group_owned = create_test_persona(db_session, None, owner_group_id=group.id)
    expected_status = {
        private.id: PersonaSharingStatus.PRIVATE,
        public.id: PersonaSharingStatus.PUBLIC,
        to_user.id: PersonaSharingStatus.SHARED,
        to_group.id: PersonaSharingStatus.SHARED,
        group_owned.id: PersonaSharingStatus.SHARED,
    }

    admin_rows = get_admin_agent_list(admin, db_session, get_editable=False)
    assert {
        row.id: row.sharing_status for row in admin_rows if row.id in expected_status
    } == expected_status

    for user in (admin, owner, member):
        for get_editable in (False, True):
            rows = get_admin_agent_list(user, db_session, get_editable=get_editable)
            full = get_persona_snapshots_for_user(
                user, db_session, get_editable=get_editable
            )
            full_by_id = {
                snapshot.id: {
                    **snapshot.model_dump(),
                    "tools": [{"id": tool.id} for tool in snapshot.tools],
                }
                for snapshot in full
            }
            assert [row.id for row in rows] == sorted(full_by_id)
            for row in rows:
                fields = row.model_dump()
                assert fields == {key: full_by_id[row.id][key] for key in fields}


def test_list_does_not_read_the_shared_users(db_session: Session) -> None:
    admin = create_test_user(db_session, "agent_list_admin", is_admin=True)
    persona = create_test_persona(db_session, admin)
    readers = [create_test_user(db_session, f"agent_list_{i}") for i in range(3)]
    for reader in readers:
        share_persona_with_user(db_session, persona, reader, VIEWER)
    db_session.expunge_all()
    loaded: list[Any] = []

    def record(instance: Any, _context: Any) -> None:
        loaded.append(instance)

    models = (User, Persona__User)
    for model in models:
        event.listen(model, "load", record)
    try:
        rows = get_admin_agent_list(admin, db_session, get_editable=False)
    finally:
        for model in models:
            event.remove(model, "load", record)

    assert persona.id in {row.id for row in rows}
    assert admin.id in {user.id for user in loaded if isinstance(user, User)}
    assert not [
        row
        for row in loaded
        if isinstance(row, Persona__User) or row.id in {r.id for r in readers}
    ]
