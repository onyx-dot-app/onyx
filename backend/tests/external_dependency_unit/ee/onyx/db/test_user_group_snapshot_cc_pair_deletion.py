"""A user group snapshot read while a connector-credential pair is deleted
from another session shows the group without that pair, and does not fail."""

import re
from collections.abc import Generator, Iterator
from contextlib import contextmanager
from typing import NamedTuple
from uuid import uuid4

import pytest
from sqlalchemy import delete, event, select
from sqlalchemy.orm import ORMExecuteState, Session

from ee.onyx.db.user_group import fetch_user_group_for_snapshot
from ee.onyx.server.user_group.models import UserGroup as UserGroupSnapshot
from onyx.db.document_set import DOCUMENT_SET_SUMMARY_LOADS
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import ConnectorManageRole
from onyx.db.models import (
    Connector,
    ConnectorCredentialPair,
    Credential,
    DocumentSet,
    DocumentSet__ConnectorCredentialPair,
    DocumentSet__UserGroup,
    UserGroup,
    UserGroup__ConnectorCredentialPair,
)
from onyx.server.features.document_set.models import DocumentSetSummary
from tests.external_dependency_unit.indexing_helpers import make_cc_pair

pytestmark = pytest.mark.usefixtures("tenant_context", "enable_ee")


class _CCPairIds(NamedTuple):
    cc_pair_id: int
    connector_id: int
    credential_id: int


class _Group(NamedTuple):
    group_id: int
    document_set_id: int
    group_cc_pair: _CCPairIds
    document_set_cc_pair: _CCPairIds


def _delete_cc_pair(ids: _CCPairIds) -> None:
    """Deletes the pair as the connector deletion task does: one commit for
    the pair, its link rows and its connector."""
    cc_pair_id, connector_id, credential_id = ids
    with get_session_with_current_tenant() as session:
        session.execute(
            delete(UserGroup__ConnectorCredentialPair).where(
                UserGroup__ConnectorCredentialPair.cc_pair_id == cc_pair_id
            )
        )
        session.execute(
            delete(DocumentSet__ConnectorCredentialPair).where(
                DocumentSet__ConnectorCredentialPair.connector_credential_pair_id
                == cc_pair_id
            )
        )
        session.execute(
            delete(ConnectorCredentialPair).where(
                ConnectorCredentialPair.id == cc_pair_id
            )
        )
        session.execute(delete(Connector).where(Connector.id == connector_id))
        session.execute(delete(Credential).where(Credential.id == credential_id))
        session.commit()


def _ids(cc_pair: ConnectorCredentialPair) -> _CCPairIds:
    return _CCPairIds(cc_pair.id, cc_pair.connector_id, cc_pair.credential_id)


@pytest.fixture
def group(db_session: Session) -> Generator[_Group, None, None]:
    group_cc_pair = _ids(make_cc_pair(db_session))
    document_set_cc_pair = _ids(make_cc_pair(db_session))
    user_group = UserGroup(name=f"snapshot-{uuid4().hex[:12]}", is_up_to_date=True)
    document_set = DocumentSet(
        name=f"snapshot-{uuid4().hex[:12]}", is_up_to_date=True, is_public=False
    )
    db_session.add_all([user_group, document_set])
    db_session.flush()
    group_id, document_set_id = user_group.id, document_set.id
    db_session.add_all(
        [
            UserGroup__ConnectorCredentialPair(
                user_group_id=group_id,
                cc_pair_id=group_cc_pair.cc_pair_id,
                is_current=True,
                role=ConnectorManageRole.EDITOR,
            ),
            DocumentSet__ConnectorCredentialPair(
                document_set_id=document_set_id,
                connector_credential_pair_id=document_set_cc_pair.cc_pair_id,
                is_current=True,
            ),
            DocumentSet__UserGroup(
                document_set_id=document_set_id, user_group_id=group_id
            ),
        ]
    )
    db_session.commit()
    yield _Group(group_id, document_set_id, group_cc_pair, document_set_cc_pair)

    db_session.rollback()
    _delete_cc_pair(group_cc_pair)
    _delete_cc_pair(document_set_cc_pair)
    db_session.execute(
        delete(DocumentSet__UserGroup).where(
            DocumentSet__UserGroup.user_group_id == group_id
        )
    )
    db_session.execute(delete(DocumentSet).where(DocumentSet.id == document_set_id))
    db_session.execute(delete(UserGroup).where(UserGroup.id == group_id))
    db_session.commit()


@contextmanager
def _delete_before_first_load(
    db_session: Session, reads: re.Pattern[str], cc_pair: _CCPairIds
) -> Iterator[None]:
    """Before the first relationship load whose SQL matches `reads`, a second
    session deletes `cc_pair` and commits."""
    fired = False

    def _before_execute(state: ORMExecuteState) -> None:
        nonlocal fired
        if fired or not state.is_relationship_load:
            return
        if reads.search(str(state.statement)):
            fired = True
            _delete_cc_pair(cc_pair)

    event.listen(db_session, "do_orm_execute", _before_execute)
    try:
        yield
    finally:
        event.remove(db_session, "do_orm_execute", _before_execute)
    assert fired, f"no relationship load matched {reads.pattern}"


def _group_snapshot(db_session: Session, group_id: int) -> UserGroupSnapshot:
    model = fetch_user_group_for_snapshot(db_session, group_id)
    assert model is not None
    return UserGroupSnapshot.from_model(model, mask_credential_prefix=True)


def test_group_cc_pair_deleted_while_the_snapshot_loads(
    db_session: Session, group: _Group
) -> None:
    """The delete lands before the first load of the group's pairs, after
    their link rows may already be read."""
    # The pair table, outside the document set's link table.
    reads_pairs = re.compile(
        r"^(?!.*document_set__connector_credential_pair).*"
        r"\bconnector_credential_pair\b",
        re.DOTALL,
    )
    with _delete_before_first_load(db_session, reads_pairs, group.group_cc_pair):
        snapshot = _group_snapshot(db_session, group.group_id)

    assert snapshot.cc_pairs == []
    assert snapshot.managed_cc_pairs == []
    assert len(snapshot.document_sets) == 1


def test_document_set_cc_pair_deleted_while_the_snapshot_loads(
    db_session: Session, group: _Group
) -> None:
    """The delete lands before the first load of a connector, after the
    document set's pairs may already be read."""
    # Only the document set's pair then has a connector to load.
    _delete_cc_pair(group.group_cc_pair)

    with _delete_before_first_load(
        db_session, re.compile(r"\bconnector\b"), group.document_set_cc_pair
    ):
        snapshot = _group_snapshot(db_session, group.group_id)

    [document_set] = snapshot.document_sets
    assert document_set.cc_pair_descriptors == []


def test_document_set_summary_with_cc_pair_deleted_while_it_loads(
    db_session: Session, group: _Group
) -> None:
    """The summary loads that the agent and document set lists share."""
    with _delete_before_first_load(
        db_session, re.compile(r"\bconnector\b"), group.document_set_cc_pair
    ):
        document_set = db_session.scalars(
            select(DocumentSet)
            .where(DocumentSet.id == group.document_set_id)
            .options(*DOCUMENT_SET_SUMMARY_LOADS)
        ).one()

    assert DocumentSetSummary.from_model(document_set).cc_pair_summaries == []
