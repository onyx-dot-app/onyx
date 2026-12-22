"""Deleting a user removes that user's rows, keeps what they shared, and leaves
every other user alone."""

from collections.abc import Generator
from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest
from pydantic import BaseModel
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from onyx.auth.invited_users import get_invited_users, write_invited_users
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import PersonaSharePermission
from onyx.db.models import (
    DocumentSet,
    DocumentSet__User,
    OAuthAccount,
    Persona,
    Persona__User,
    SamlAccount,
    User,
    User__UserGroup,
)
from onyx.db.users import delete_user_from_db
from tests.external_dependency_unit.conftest import (
    create_test_user,
    delete_test_users_and_owned_rows,
)
from tests.external_dependency_unit.db.agent_sharing_helpers import (
    create_test_persona,
    share_persona_with_user,
)

# The rows that belong to one user and go with them.
_USER_ROW_MODELS = [
    DocumentSet__User,
    OAuthAccount,
    Persona__User,
    SamlAccount,
    User__UserGroup,
]


class _Owned(BaseModel):
    user_id: UUID
    email: str
    document_set_id: int
    persona_id: int


def _create_owned(db_session: Session) -> _Owned:
    user = create_test_user(db_session, "delete-rows")
    document_set = DocumentSet(name=f"delete-rows-{uuid4().hex}", user_id=user.id)
    db_session.add_all(
        [
            document_set,
            SamlAccount(
                user_id=user.id,
                encrypted_cookie=uuid4().hex,
                expires_at=datetime.now(UTC),
            ),
            OAuthAccount(
                user_id=user.id,
                oauth_name="google",
                account_id=uuid4().hex,
                account_email=user.email,
                access_token="access",
                refresh_token="",
            ),
        ]
    )
    db_session.commit()
    persona = create_test_persona(db_session, user)
    return _Owned(
        user_id=user.id,
        email=user.email,
        document_set_id=document_set.id,
        persona_id=persona.id,
    )


@pytest.fixture
def two_users(db_session: Session) -> Generator[tuple[_Owned, _Owned], None, None]:
    """Two users who each own a document set and an agent, and share both with
    the other. Both are invited."""
    invited_before = get_invited_users()
    pair = _create_owned(db_session), _create_owned(db_session)
    for owner, viewer in (pair, pair[::-1]):
        persona = db_session.get_one(Persona, owner.persona_id)
        share_persona_with_user(
            db_session,
            persona,
            db_session.get_one(User, viewer.user_id),
            PersonaSharePermission.VIEWER,
        )
        db_session.add(
            DocumentSet__User(
                document_set_id=owner.document_set_id, user_id=viewer.user_id
            )
        )
    db_session.commit()
    write_invited_users([*invited_before, *(user.email for user in pair)])

    yield pair

    db_session.rollback()
    write_invited_users(invited_before)
    document_set_ids = [user.document_set_id for user in pair]
    persona_ids = [user.persona_id for user in pair]
    db_session.execute(
        delete(DocumentSet__User).where(
            DocumentSet__User.document_set_id.in_(document_set_ids)
        )
    )
    db_session.execute(delete(DocumentSet).where(DocumentSet.id.in_(document_set_ids)))
    db_session.execute(
        delete(Persona__User).where(Persona__User.persona_id.in_(persona_ids))
    )
    db_session.execute(delete(Persona).where(Persona.id.in_(persona_ids)))
    db_session.execute(
        delete(SamlAccount).where(
            SamlAccount.user_id.in_([user.user_id for user in pair])
        )
    )
    db_session.commit()
    delete_test_users_and_owned_rows(
        db_session,
        [user.user_id for user in pair],
        [user.email for user in pair],
    )


def test_deleting_a_user_touches_only_their_rows(
    db_session: Session, two_users: tuple[_Owned, _Owned]
) -> None:
    deleted, kept = two_users

    delete_user_from_db(db_session.get_one(User, deleted.user_id), db_session)

    # Another session sees only what the delete committed.
    with get_session_with_current_tenant() as other_session:
        assert other_session.get(User, deleted.user_id) is None
        assert other_session.get(User, kept.user_id) is not None
        for model in _USER_ROW_MODELS:
            column = model.__table__.c.user_id
            owners = other_session.scalars(
                select(column).where(column.in_([deleted.user_id, kept.user_id]))
            ).all()
            assert owners == [kept.user_id], model

        # What the user owned stays, with no owner.
        for model, deleted_id, kept_id in (
            (DocumentSet, deleted.document_set_id, kept.document_set_id),
            (Persona, deleted.persona_id, kept.persona_id),
        ):
            assert other_session.get_one(model, deleted_id).user_id is None
            assert other_session.get_one(model, kept_id).user_id == kept.user_id
        assert not other_session.get_one(Persona, deleted.persona_id).deleted

    invited = get_invited_users()
    assert deleted.email not in invited
    assert kept.email in invited
