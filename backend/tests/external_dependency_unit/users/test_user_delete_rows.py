"""Deleting a user removes that user's rows, keeps what they shared, and leaves
every other user alone."""

from collections.abc import Callable, Generator
from contextlib import suppress
from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest
from pydantic import BaseModel
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from onyx.auth.invited_users import get_invited_users, write_invited_users
from onyx.configs.constants import KV_USER_STORE_KEY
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
from onyx.key_value_store.factory import get_kv_store
from onyx.key_value_store.interface import KvKeyNotFoundError
from tests.external_dependency_unit.conftest import MakeTestUser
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


@pytest.fixture
def invitations() -> Generator[None, None, None]:
    """Restores the invitation list, which can be absent."""
    store = get_kv_store()
    try:
        before = store.load(KV_USER_STORE_KEY)
    except KvKeyNotFoundError:
        before = None
    try:
        yield
    finally:
        if before is not None:
            store.store(KV_USER_STORE_KEY, before)
        else:
            with suppress(KvKeyNotFoundError):
                store.delete(KV_USER_STORE_KEY)


@pytest.fixture
def make_owner(
    db_session: Session, make_test_user: MakeTestUser
) -> Generator[Callable[[], _Owned], None, None]:
    """Makes a user with a SAML and an OAuth account, who owns a document set
    and an agent. `make_test_user` deletes the user after this teardown."""
    user_ids: list[UUID] = []
    document_set_ids: list[int] = []
    persona_ids: list[int] = []

    def make() -> _Owned:
        user = make_test_user("delete-rows")
        user_ids.append(user.id)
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
        document_set_ids.append(document_set.id)
        persona = create_test_persona(db_session, user)
        persona_ids.append(persona.id)
        return _Owned(
            user_id=user.id,
            email=user.email,
            document_set_id=document_set.id,
            persona_id=persona.id,
        )

    try:
        yield make
    finally:
        db_session.rollback()
        for statement in (
            delete(DocumentSet__User).where(
                DocumentSet__User.document_set_id.in_(document_set_ids)
            ),
            delete(DocumentSet).where(DocumentSet.id.in_(document_set_ids)),
            delete(Persona__User).where(Persona__User.persona_id.in_(persona_ids)),
            delete(Persona).where(Persona.id.in_(persona_ids)),
            delete(SamlAccount).where(SamlAccount.user_id.in_(user_ids)),
        ):
            db_session.execute(statement)
        db_session.commit()


@pytest.fixture
def two_users(
    db_session: Session,
    make_owner: Callable[[], _Owned],
    invitations: None,  # noqa: ARG001
) -> tuple[_Owned, _Owned]:
    """Two owners who share their document set and agent with each other. Both
    are invited."""
    pair = make_owner(), make_owner()
    for owner, viewer in (pair, pair[::-1]):
        share_persona_with_user(
            db_session,
            db_session.get_one(Persona, owner.persona_id),
            db_session.get_one(User, viewer.user_id),
            PersonaSharePermission.VIEWER,
        )
        db_session.add(
            DocumentSet__User(
                document_set_id=owner.document_set_id, user_id=viewer.user_id
            )
        )
    db_session.commit()
    write_invited_users([*get_invited_users(), *(user.email for user in pair)])
    return pair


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
