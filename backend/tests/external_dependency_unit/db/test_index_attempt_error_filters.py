"""The error list of all connectors: each filter leaves out only what it names,
and the total counts every page."""

from collections.abc import Callable, Generator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import delete
from sqlalchemy.orm import Session

from onyx.db.enums import IndexingStatus
from onyx.db.index_attempt import get_index_attempt_errors_across_connectors
from onyx.db.models import ConnectorCredentialPair, IndexAttempt, IndexAttemptError
from tests.external_dependency_unit.indexing_helpers import (
    cleanup_cc_pair,
    make_cc_pair,
    make_index_attempt,
)

_NOON = datetime(2026, 1, 1, 12, tzinfo=UTC)
_HOUR = timedelta(hours=1)


@pytest.fixture
def make_pair(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
) -> Generator[Callable[[], ConnectorCredentialPair], None, None]:
    pairs: list[ConnectorCredentialPair] = []
    pair_ids: list[int] = []

    def make() -> ConnectorCredentialPair:
        pair = make_cc_pair(db_session)
        pairs.append(pair)
        pair_ids.append(pair.id)
        return pair

    try:
        yield make
    finally:
        db_session.rollback()
        for model in (IndexAttemptError, IndexAttempt):
            db_session.execute(
                delete(model).where(model.connector_credential_pair_id.in_(pair_ids))
            )
        db_session.commit()
        for pair in pairs:
            cleanup_cc_pair(db_session, pair)


@pytest.fixture
def pair_id(
    db_session: Session, make_pair: Callable[[], ConnectorCredentialPair]
) -> int:
    """A pair with four errors, named by how they differ from the one at noon.
    A second pair has one more error at noon."""
    pair, other_pair = make_pair(), make_pair()

    def add_error(
        pair: ConnectorCredentialPair, name: str, created: datetime, **values: Any
    ) -> None:
        attempt = make_index_attempt(
            db_session, pair, IndexingStatus.COMPLETED_WITH_ERRORS, _NOON, _NOON
        )
        row = {"error_type": "TimeoutError", "is_resolved": False, **values}
        db_session.add(
            IndexAttemptError(
                index_attempt_id=attempt.id,
                connector_credential_pair_id=pair.id,
                document_id=name,
                failure_message=name,
                time_created=created,
                **row,
            )
        )

    # Not in time order, so the query must sort them.
    add_error(pair, "noon", _NOON)
    add_error(pair, "late", _NOON + 2 * _HOUR)
    add_error(pair, "early", _NOON - _HOUR, error_type="ValueError")
    add_error(pair, "resolved", _NOON + _HOUR, is_resolved=True)
    add_error(other_pair, "other pair", _NOON)
    db_session.commit()
    return pair.id


@pytest.mark.parametrize(
    "filters, expected",
    [
        ({}, ["late", "noon", "early"]),
        ({"unresolved_only": False}, ["late", "resolved", "noon", "early"]),
        ({"error_type": "TimeoutError"}, ["late", "noon"]),
        ({"start_time": _NOON}, ["late", "noon"]),
        ({"end_time": _NOON}, ["noon", "early"]),
        ({"start_time": _NOON, "end_time": _NOON}, ["noon"]),
        ({"error_type": "KeyError"}, []),
    ],
    ids=["open", "all", "type", "start", "end", "range", "none"],
)
def test_filters(
    db_session: Session, pair_id: int, filters: dict[str, Any], expected: list[str]
) -> None:
    errors, total = get_index_attempt_errors_across_connectors(
        db_session, cc_pair_id=pair_id, **filters
    )

    assert [error.document_id for error in errors] == expected
    assert total == len(expected)


def test_without_a_pair_it_lists_every_pair(db_session: Session, pair_id: int) -> None:
    errors, total = get_index_attempt_errors_across_connectors(
        db_session, start_time=_NOON, end_time=_NOON
    )

    # The database can hold errors of other tests, but not at this time.
    assert {error.document_id for error in errors} == {"noon", "other pair"}
    assert total == 2
    assert pair_id in {error.connector_credential_pair_id for error in errors}


def test_a_page_is_part_of_the_total(db_session: Session, pair_id: int) -> None:
    pages = [
        get_index_attempt_errors_across_connectors(
            db_session, cc_pair_id=pair_id, page=page, page_size=2
        )
        for page in range(3)
    ]

    assert [[error.document_id for error in errors] for errors, _ in pages] == [
        ["late", "noon"],
        ["early"],
        [],
    ]
    assert [total for _, total in pages] == [3, 3, 3]
