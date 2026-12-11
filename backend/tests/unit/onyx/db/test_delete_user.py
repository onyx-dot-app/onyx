from collections.abc import Iterator
from typing import Any
from unittest.mock import MagicMock, patch
from uuid import UUID, uuid4

import pytest

from onyx.db.models import (
    DocumentSet,
    DocumentSet__User,
    Persona,
    Persona__User,
    SamlAccount,
    User__UserGroup,
)
from onyx.db.users import delete_user_from_db


@pytest.fixture(autouse=True)
def _no_sandbox_archive_cleanup() -> Iterator[None]:
    """Sandbox archive cleanup has its own tests and needs a real session."""
    with patch("onyx.db.users.schedule_sandbox_archive_deletes__no_commit"):
        yield


def _mock_user(
    user_id: UUID | None = None, email: str = "test@example.com"
) -> MagicMock:
    user = MagicMock()
    user.id = user_id or uuid4()
    user.email = email
    user.oauth_accounts = []
    return user


def _make_query_chain() -> MagicMock:
    """Returns a mock that supports .filter(...).delete() and .filter(...).update(...)"""
    chain = MagicMock()
    chain.filter.return_value = chain
    return chain


@patch("onyx.db.users.remove_user_from_invited_users")
@patch(
    "onyx.db.users.fetch_ee_implementation_or_noop",
    return_value=lambda **_kwargs: None,
)
def test_delete_user_nulls_out_document_set_ownership(
    _mock_ee: Any, _mock_remove_invited: Any
) -> None:
    user = _mock_user()
    db_session = MagicMock()
    db_session.scalars.return_value.all.return_value = []

    query_chains: dict[type, MagicMock] = {}

    def query_side_effect(model: type) -> MagicMock:
        if model not in query_chains:
            query_chains[model] = _make_query_chain()
        return query_chains[model]

    db_session.query.side_effect = query_side_effect

    delete_user_from_db(user, db_session)

    # Verify DocumentSet.user_id is nulled out (update, not delete)
    doc_set_chain = query_chains[DocumentSet]
    doc_set_chain.filter.assert_called()
    doc_set_chain.filter.return_value.update.assert_called_once_with(
        {DocumentSet.user_id: None}
    )

    # Owned personas are orphaned the same way, never soft-deleted
    persona_chain = query_chains[Persona]
    persona_chain.filter.return_value.update.assert_called_once_with(
        {Persona.user_id: None}, synchronize_session="fetch"
    )
    persona_chain.filter.return_value.delete.assert_not_called()


@patch("onyx.db.users.remove_user_from_invited_users")
@patch(
    "onyx.db.users.fetch_ee_implementation_or_noop",
    return_value=lambda **_kwargs: None,
)
def test_delete_user_cleans_up_join_tables(
    _mock_ee: Any, _mock_remove_invited: Any
) -> None:
    user = _mock_user()
    db_session = MagicMock()
    db_session.scalars.return_value.all.return_value = []

    query_chains: dict[type, MagicMock] = {}

    def query_side_effect(model: type) -> MagicMock:
        if model not in query_chains:
            query_chains[model] = _make_query_chain()
        return query_chains[model]

    db_session.query.side_effect = query_side_effect

    delete_user_from_db(user, db_session)

    for model in [DocumentSet__User, Persona__User, User__UserGroup, SamlAccount]:
        chain = query_chains[model]
        chain.filter.return_value.delete.assert_called_once()


@patch("onyx.db.users.remove_user_from_invited_users")
@patch(
    "onyx.db.users.fetch_ee_implementation_or_noop",
    return_value=lambda **_kwargs: None,
)
def test_delete_user_commits_and_removes_invited(
    _mock_ee: Any, mock_remove_invited: Any
) -> None:
    user = _mock_user(email="deleted@example.com")
    db_session = MagicMock()
    db_session.scalars.return_value.all.return_value = []
    db_session.query.return_value = _make_query_chain()

    delete_user_from_db(user, db_session)

    db_session.delete.assert_called_once_with(user)
    db_session.commit.assert_called_once()
    mock_remove_invited.assert_called_once_with("deleted@example.com")


@patch("onyx.db.users.remove_user_from_invited_users")
@patch(
    "onyx.db.users.fetch_ee_implementation_or_noop",
    return_value=lambda **_kwargs: None,
)
def test_delete_user_deletes_oauth_accounts(
    _mock_ee: Any, _mock_remove_invited: Any
) -> None:
    user = _mock_user()
    oauth1 = MagicMock()
    oauth2 = MagicMock()
    user.oauth_accounts = [oauth1, oauth2]
    db_session = MagicMock()
    db_session.scalars.return_value.all.return_value = []
    db_session.query.return_value = _make_query_chain()

    delete_user_from_db(user, db_session)

    db_session.delete.assert_any_call(oauth1)
    db_session.delete.assert_any_call(oauth2)
