"""A hierarchy parent (e.g. a Slack channel) that indexing or pruning links to
a pair for the first time gets a pending backfill from the indexing start,
queued in the transaction that links it. The pair queues none until a complete
run has linked its parents. A run that does not read the parent from the
indexing start asks for it: an update run, an edit's backfill over a part of
the history, and the retry of failed documents. The beat folds the pair's
waiting requests of this kind into one attempt, which carries the parents."""

import contextvars
import threading
from collections.abc import Generator
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
from sqlalchemy import delete, select, text
from sqlalchemy.orm import Session

from onyx.background.celery.tasks.docprocessing.tasks import _kickoff_indexing_tasks
from onyx.background.indexing import run_targeted_reindex
from onyx.background.indexing.run_docfetching import connector_document_extraction
from onyx.configs.constants import DocumentSource
from onyx.connectors.models import HierarchyNode as PydanticHierarchyNode
from onyx.db.backfill_models import BackfillSpec, NewParentBackfill, PendingBackfill
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.engine.time_utils import get_db_current_time
from onyx.db.enums import (
    ConnectorCredentialPairStatus,
    HierarchyNodeType,
    IndexingStatus,
)
from onyx.db.hierarchy import (
    ensure_source_node_exists,
    persist_hierarchy_nodes_for_cc_pair,
    upsert_hierarchy_node_cc_pair_entries,
)
from onyx.db.indexing_coordination import IndexingCoordination
from onyx.db.models import (
    ConnectorCredentialPair,
    HierarchyNode,
    IndexAttempt,
    SearchSettings,
)
from onyx.db.new_parent_backfill import (
    mark_hierarchy_nodes_linked__no_commit,
    request_new_parent_backfill__no_commit,
)
from onyx.db.search_settings import get_current_search_settings
from onyx.redis.redis_pool import get_redis_client
from shared_configs.contextvars import get_current_tenant_id
from tests.external_dependency_unit.indexing_helpers import (
    cleanup_cc_pair,
    make_cc_pair,
)

_SOURCE = DocumentSource.MOCK_CONNECTOR
_RUN_DOCFETCHING = "onyx.background.indexing.run_docfetching"
_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
_OLD = datetime(2020, 1, 1, tzinfo=timezone.utc)
_RUN_START = datetime(2026, 6, 1, tzinfo=timezone.utc)
_CHANNELS_FROM_RUN_START = NewParentBackfill(
    node_type=HierarchyNodeType.CHANNEL, covered_from=_RUN_START
)
# The end of the pair's last update run. The next one starts 30 minutes
# before it.
_CURSOR = datetime(2026, 7, 1, tzinfo=timezone.utc)


def _channel_backfill(
    _source: DocumentSource, covered_from: datetime | None
) -> NewParentBackfill:
    """The mock source as a source that asks for a backfill of new channels."""
    return NewParentBackfill(
        node_type=HierarchyNodeType.CHANNEL, covered_from=covered_from
    )


class _Pair:
    """A cc-pair and the raw ids of the nodes that a test makes for it."""

    def __init__(self, cc_pair: ConnectorCredentialPair) -> None:
        self.cc_pair = cc_pair
        self.tag = uuid4().hex[:8]

    def raw_id(self, name: str) -> str:
        return f"{name}_{self.tag}"


@pytest.fixture
def pair(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
) -> Generator[_Pair, None, None]:
    ensure_source_node_exists(db_session, _SOURCE)
    made = _Pair(make_cc_pair(db_session, source=_SOURCE))
    # A complete run linked the pair's parents, so a new link is a new parent.
    made.cc_pair.hierarchy_nodes_linked = True
    db_session.commit()
    try:
        yield made
    finally:
        db_session.rollback()
        db_session.execute(
            delete(IndexAttempt).where(
                IndexAttempt.connector_credential_pair_id == made.cc_pair.id
            )
        )
        db_session.execute(
            delete(HierarchyNode).where(HierarchyNode.raw_node_id.like(f"%_{made.tag}"))
        )
        db_session.commit()
        cleanup_cc_pair(db_session, made.cc_pair)


@pytest.fixture
def search_settings(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
) -> SearchSettings:
    return get_current_search_settings(db_session)


@pytest.fixture
def connector_runner() -> Generator[MagicMock, None, None]:
    """The runner of a docfetching run, with no source, storage or cache."""
    runner = MagicMock()
    runner.connector.build_dummy_checkpoint.return_value = MagicMock(has_more=True)
    with (
        patch(f"{_RUN_DOCFETCHING}.get_document_batch_storage"),
        patch(f"{_RUN_DOCFETCHING}.MemoryTracer"),
        patch(f"{_RUN_DOCFETCHING}._get_connector_runner", return_value=runner),
        patch(f"{_RUN_DOCFETCHING}.save_checkpoint"),
        patch(f"{_RUN_DOCFETCHING}.get_redis_client"),
        patch(f"{_RUN_DOCFETCHING}.ensure_source_node_exists"),
    ):
        yield runner


def _node(
    raw_id: str,
    created_at: datetime | None = _OLD,
    node_type: HierarchyNodeType = HierarchyNodeType.CHANNEL,
    raw_parent_id: str | None = None,
) -> PydanticHierarchyNode:
    return PydanticHierarchyNode(
        raw_node_id=raw_id,
        raw_parent_id=raw_parent_id,
        display_name=raw_id,
        node_type=node_type,
        created_at=created_at,
    )


def _persist(
    db_session: Session,
    pair: _Pair,
    nodes: list[PydanticHierarchyNode],
    backfill: NewParentBackfill | None = _CHANNELS_FROM_RUN_START,
) -> None:
    persist_hierarchy_nodes_for_cc_pair(
        db_session=db_session,
        nodes=nodes,
        source=_SOURCE,
        connector_id=pair.cc_pair.connector_id,
        credential_id=pair.cc_pair.credential_id,
        new_parent_backfill=backfill,
    )


def _pending(db_session: Session, pair: _Pair) -> list[PendingBackfill]:
    db_session.expire_all()
    return db_session.scalars(
        select(ConnectorCredentialPair.pending_backfills).where(
            ConnectorCredentialPair.id == pair.cc_pair.id
        )
    ).one()


def _parent_ids(db_session: Session, pair: _Pair) -> list[list[str] | None]:
    return [
        pending.backfill.parent_raw_node_ids for pending in _pending(db_session, pair)
    ]


def _run_beat(
    db_session: Session, pair: _Pair, search_settings: SearchSettings
) -> None:
    db_session.expire_all()
    _kickoff_indexing_tasks(
        celery_app=MagicMock(),
        db_session=db_session,
        search_settings=search_settings,
        cc_pair_ids=[pair.cc_pair.id],
        secondary_index_building=False,
        redis_client=get_redis_client(),
        lock_beat=MagicMock(),
        tenant_id=get_current_tenant_id(),
    )
    db_session.expire_all()


def _index_once(
    db_session: Session, pair: _Pair, search_settings: SearchSettings
) -> None:
    """A finished normal run, so the pair is not due without refresh_freq."""
    db_session.add(
        IndexAttempt(
            connector_credential_pair_id=pair.cc_pair.id,
            search_settings_id=search_settings.id,
            from_beginning=False,
            status=IndexingStatus.SUCCESS,
        )
    )
    db_session.commit()


def _backfill_attempts(db_session: Session, pair: _Pair) -> list[IndexAttempt]:
    db_session.expire_all()
    return list(
        db_session.scalars(
            select(IndexAttempt)
            .where(
                IndexAttempt.connector_credential_pair_id == pair.cc_pair.id,
                IndexAttempt.is_backfill.is_(True),
            )
            .order_by(IndexAttempt.id)
        ).all()
    )


def test_a_new_parent_queues_a_backfill_from_the_indexing_start(
    db_session: Session, pair: _Pair
) -> None:
    # The column is naive and holds UTC.
    pair.cc_pair.connector.indexing_start = datetime(2024, 3, 1)
    db_session.commit()
    before = get_db_current_time(db_session)

    _persist(db_session, pair, [_node(pair.raw_id("C1"))])

    [pending] = _pending(db_session, pair)
    assert pending.backfill.parent_raw_node_ids == [pair.raw_id("C1")]
    assert pending.backfill.connector_config_override is None
    assert pending.backfill.window_start == datetime(2024, 3, 1, tzinfo=timezone.utc)
    assert before <= pending.backfill.window_end <= get_db_current_time(db_session)
    assert pending.requested_at == pending.backfill.window_end
    assert pending.attempt_id is None


def test_without_an_indexing_start_the_window_starts_at_the_epoch(
    db_session: Session, pair: _Pair
) -> None:
    _persist(db_session, pair, [_node(pair.raw_id("C1"))])

    [pending] = _pending(db_session, pair)
    assert pending.backfill.window_start == _EPOCH


def test_a_parent_that_the_pair_has_queues_nothing(
    db_session: Session, pair: _Pair
) -> None:
    _persist(db_session, pair, [_node(pair.raw_id("C1"))])

    _persist(db_session, pair, [_node(pair.raw_id("C1")), _node(pair.raw_id("C2"))])

    assert _parent_ids(db_session, pair) == [[pair.raw_id("C1")], [pair.raw_id("C2")]]


def test_a_link_made_without_the_request_is_not_new_later(
    db_session: Session, pair: _Pair
) -> None:
    """A first index links every parent and asks for no backfill."""
    _persist(db_session, pair, [_node(pair.raw_id("C1"))], backfill=None)

    _persist(db_session, pair, [_node(pair.raw_id("C1"))])

    assert _pending(db_session, pair) == []


@pytest.mark.parametrize(
    ("created_at", "covered_from", "queued"),
    [
        pytest.param(_RUN_START - timedelta(seconds=1), _RUN_START, True, id="older"),
        pytest.param(_RUN_START, _RUN_START, False, id="created-in-the-window"),
        pytest.param(None, _RUN_START, True, id="creation-time-unknown"),
        # A prune has no window: the update runs can start after the creation.
        pytest.param(_RUN_START, None, True, id="no-window"),
    ],
)
def test_a_parent_that_the_run_reads_from_its_creation_queues_nothing(
    db_session: Session,
    pair: _Pair,
    created_at: datetime | None,
    covered_from: datetime | None,
    queued: bool,
) -> None:
    _persist(
        db_session,
        pair,
        [_node(pair.raw_id("C1"), created_at=created_at)],
        backfill=NewParentBackfill(
            node_type=HierarchyNodeType.CHANNEL, covered_from=covered_from
        ),
    )

    assert bool(_pending(db_session, pair)) is queued


def test_only_yielded_parents_of_the_type_queue_a_backfill(
    db_session: Session, pair: _Pair
) -> None:
    """The upsert makes a STUB for the folder's missing parent. Neither the
    folder nor the STUB is a channel that the connector yielded."""
    _persist(
        db_session,
        pair,
        [
            _node(
                pair.raw_id("F1"),
                node_type=HierarchyNodeType.FOLDER,
                raw_parent_id=pair.raw_id("missing"),
            ),
            _node(pair.raw_id("C1")),
        ],
    )

    assert _parent_ids(db_session, pair) == [[pair.raw_id("C1")]]


def test_no_backfill_when_the_indexing_start_is_not_in_the_past(
    db_session: Session, pair: _Pair
) -> None:
    pair.cc_pair.connector.indexing_start = datetime.now(timezone.utc).replace(
        tzinfo=None
    ) + timedelta(days=1)
    db_session.commit()

    _persist(db_session, pair, [_node(pair.raw_id("C1"))])

    assert _pending(db_session, pair) == []


def test_no_backfill_for_a_pair_that_is_being_deleted(
    db_session: Session, pair: _Pair
) -> None:
    pair.cc_pair.status = ConnectorCredentialPairStatus.DELETING
    db_session.commit()

    _persist(db_session, pair, [_node(pair.raw_id("C1"))])

    assert _pending(db_session, pair) == []


def test_no_backfill_until_a_complete_run_linked_the_parents(
    db_session: Session, pair: _Pair
) -> None:
    """A pair from a version that stored no links: its next run links every
    parent, and none of them is new."""
    pair.cc_pair.hierarchy_nodes_linked = False
    db_session.commit()

    _persist(db_session, pair, [_node(pair.raw_id("C1"))])

    assert _pending(db_session, pair) == []

    mark_hierarchy_nodes_linked__no_commit(db_session, pair.cc_pair.id)
    db_session.commit()
    _persist(db_session, pair, [_node(pair.raw_id("C1")), _node(pair.raw_id("C2"))])

    assert _parent_ids(db_session, pair) == [[pair.raw_id("C2")]]


@pytest.mark.parametrize(
    ("is_backfill", "fails", "expect_linked"),
    [
        pytest.param(False, False, True, id="complete-run"),
        pytest.param(False, True, False, id="failed-run"),
        # A backfill reads only a part of the source.
        pytest.param(True, False, False, id="backfill"),
    ],
)
def test_only_a_complete_normal_run_marks_the_parents_linked(
    db_session: Session,
    pair: _Pair,
    search_settings: SearchSettings,
    connector_runner: MagicMock,
    is_backfill: bool,
    fails: bool,
    expect_linked: bool,
) -> None:
    pair.cc_pair.hierarchy_nodes_linked = False
    db_session.commit()
    attempt_id = IndexingCoordination.try_create_index_attempt(
        db_session=db_session,
        cc_pair_id=pair.cc_pair.id,
        search_settings_id=search_settings.id,
        celery_task_id=f"test_{uuid4().hex[:8]}",
        backfill=(
            BackfillSpec(window_start=_OLD, window_end=_RUN_START)
            if is_backfill
            else None
        ),
    )
    assert attempt_id is not None
    attempt = db_session.get(IndexAttempt, attempt_id)
    assert attempt is not None
    attempt.status = IndexingStatus.IN_PROGRESS
    db_session.commit()
    if fails:
        connector_runner.run.side_effect = RuntimeError("the source is down")
    else:
        connector_runner.run.return_value = iter(
            [([], None, None, MagicMock(has_more=False))]
        )

    def run() -> None:
        connector_document_extraction(
            app=MagicMock(),
            index_attempt_id=attempt_id,
            cc_pair_id=pair.cc_pair.id,
            search_settings_id=search_settings.id,
            tenant_id=get_current_tenant_id(),
            callback=None,
        )

    if fails:
        with pytest.raises(RuntimeError, match="the source is down"):
            run()
    else:
        run()

    db_session.expire_all()
    linked = db_session.scalar(
        select(ConnectorCredentialPair.hierarchy_nodes_linked).where(
            ConnectorCredentialPair.id == pair.cc_pair.id
        )
    )
    assert linked is expect_linked


@pytest.mark.parametrize(
    ("window_end", "expect_request"),
    [
        # An earlier indexing start: the backfill ends at the old start, and
        # the update runs read the channel only from their window.
        pytest.param(_OLD, True, id="part-of-the-history"),
        # Items that an edit added: the backfill ends at the edit, and the
        # update runs go on from before that.
        pytest.param(_CURSOR, False, id="up-to-the-update-runs"),
    ],
)
def test_an_edit_backfill_asks_for_the_history_that_it_does_not_read(
    db_session: Session,
    pair: _Pair,
    search_settings: SearchSettings,
    connector_runner: MagicMock,
    window_end: datetime,
    expect_request: bool,
) -> None:
    db_session.add(
        IndexAttempt(
            connector_credential_pair_id=pair.cc_pair.id,
            search_settings_id=search_settings.id,
            from_beginning=False,
            status=IndexingStatus.SUCCESS,
            poll_range_start=_CURSOR - timedelta(hours=1),
            poll_range_end=_CURSOR,
        )
    )
    db_session.commit()
    attempt_id = IndexingCoordination.try_create_index_attempt(
        db_session=db_session,
        cc_pair_id=pair.cc_pair.id,
        search_settings_id=search_settings.id,
        celery_task_id=f"test_{uuid4().hex[:8]}",
        backfill=BackfillSpec(window_start=_EPOCH, window_end=window_end),
    )
    assert attempt_id is not None
    attempt = db_session.get(IndexAttempt, attempt_id)
    assert attempt is not None
    attempt.status = IndexingStatus.IN_PROGRESS
    db_session.commit()
    connector_runner.run.return_value = iter(
        [([], [_node(pair.raw_id("C1"))], None, MagicMock(has_more=False))]
    )

    with (
        patch(f"{_RUN_DOCFETCHING}.source_new_parent_backfill", _channel_backfill),
        patch(f"{_RUN_DOCFETCHING}.cache_hierarchy_nodes_batch"),
    ):
        connector_document_extraction(
            app=MagicMock(),
            index_attempt_id=attempt_id,
            cc_pair_id=pair.cc_pair.id,
            search_settings_id=search_settings.id,
            tenant_id=get_current_tenant_id(),
            callback=None,
        )

    expected = [[pair.raw_id("C1")]] if expect_request else []
    assert _parent_ids(db_session, pair) == expected


def test_a_retry_of_failed_documents_asks_for_the_backfill_of_a_parent_that_it_links(
    db_session: Session, pair: _Pair
) -> None:
    """A prune removed the link while the bot was out of the channel. The
    retry links the channel again and reads only the failed documents."""
    with (
        patch.object(
            run_targeted_reindex, "source_new_parent_backfill", _channel_backfill
        ),
        patch.object(run_targeted_reindex, "cache_hierarchy_nodes_batch"),
    ):
        run_targeted_reindex._persist_hierarchy_nodes(
            nodes=[_node(pair.raw_id("C1"))],
            cc_pair=pair.cc_pair,
            tenant_id=get_current_tenant_id(),
            db_session=db_session,
        )

    assert _parent_ids(db_session, pair) == [[pair.raw_id("C1")]]


def test_the_beat_runs_the_waiting_requests_as_one_attempt(
    db_session: Session, pair: _Pair, search_settings: SearchSettings
) -> None:
    """Indexing queues one request per batch of nodes."""
    _index_once(db_session, pair, search_settings)
    _persist(db_session, pair, [_node(pair.raw_id("C2"))])
    _persist(db_session, pair, [_node(pair.raw_id("C1"))])
    first, second = _pending(db_session, pair)

    _run_beat(db_session, pair, search_settings)

    [attempt] = _backfill_attempts(db_session, pair)
    assert attempt.backfill_parent_raw_node_ids == [
        pair.raw_id("C1"),
        pair.raw_id("C2"),
    ]
    assert attempt.connector_config_override is None
    assert attempt.poll_range_start == _EPOCH
    assert attempt.poll_range_end == second.backfill.window_end
    [merged] = _pending(db_session, pair)
    assert merged.request_id == first.request_id
    assert merged.attempt_id == attempt.id
    assert merged.requested_at == second.requested_at
    assert merged.backfill.parent_raw_node_ids == attempt.backfill_parent_raw_node_ids


def test_a_request_with_an_attempt_and_an_edit_backfill_are_not_merged(
    db_session: Session, pair: _Pair, search_settings: SearchSettings
) -> None:
    _index_once(db_session, pair, search_settings)
    _persist(db_session, pair, [_node(pair.raw_id("C1"))])
    _run_beat(db_session, pair, search_settings)
    [running] = _backfill_attempts(db_session, pair)
    edit_backfill = PendingBackfill(
        request_id=uuid4(),
        requested_at=get_db_current_time(db_session),
        backfill=BackfillSpec(window_start=_OLD, window_end=_RUN_START),
    )
    pair.cc_pair.pending_backfills = [*_pending(db_session, pair), edit_backfill]
    db_session.commit()
    _persist(db_session, pair, [_node(pair.raw_id("C2"))])

    running.status = IndexingStatus.SUCCESS
    db_session.commit()
    _run_beat(db_session, pair, search_settings)
    edit_attempt = _backfill_attempts(db_session, pair)[-1]
    edit_attempt.status = IndexingStatus.SUCCESS
    db_session.commit()
    _run_beat(db_session, pair, search_settings)

    attempts = _backfill_attempts(db_session, pair)
    assert [attempt.backfill_parent_raw_node_ids for attempt in attempts] == [
        [pair.raw_id("C1")],
        None,
        [pair.raw_id("C2")],
    ]


def test_a_request_that_failed_is_not_merged(
    db_session: Session, pair: _Pair, search_settings: SearchSettings
) -> None:
    """It keeps its retry delay, and its parents cannot fail the backfill of
    the parents that are found later."""
    _index_once(db_session, pair, search_settings)
    _persist(db_session, pair, [_node(pair.raw_id("C1"))])
    _run_beat(db_session, pair, search_settings)
    [failed_attempt] = _backfill_attempts(db_session, pair)
    failed_attempt.status = IndexingStatus.FAILED
    db_session.commit()
    _persist(db_session, pair, [_node(pair.raw_id("C2"))])

    # C1 waits for its retry, so the beat runs C2 without it.
    _run_beat(db_session, pair, search_settings)

    later_attempt = _backfill_attempts(db_session, pair)[-1]
    assert later_attempt.backfill_parent_raw_node_ids == [pair.raw_id("C2")]
    failed, later = _pending(db_session, pair)
    assert failed.backfill.parent_raw_node_ids == [pair.raw_id("C1")]
    assert (failed.failure_count, failed.attempt_id) == (1, None)
    assert later.attempt_id == later_attempt.id

    later_attempt.status = IndexingStatus.SUCCESS
    db_session.commit()
    _persist(db_session, pair, [_node(pair.raw_id("C3"))])
    waiting = _pending(db_session, pair)[-1]
    pair.cc_pair.pending_backfills = [
        failed.model_copy(update={"retry_after": get_db_current_time(db_session)}),
        waiting,
    ]
    db_session.commit()

    # C1 is ready again and is the oldest. It takes no other request with it.
    _run_beat(db_session, pair, search_settings)

    retry_attempt = _backfill_attempts(db_session, pair)[-1]
    assert retry_attempt.backfill_parent_raw_node_ids == [pair.raw_id("C1")]
    assert _parent_ids(db_session, pair) == [[pair.raw_id("C1")], [pair.raw_id("C3")]]


def test_two_writers_that_link_parents_to_one_pair_do_not_deadlock(
    db_session: Session,
    pair: _Pair,
    tenant_context: None,  # noqa: ARG001
) -> None:
    """Each writer holds a key share lock on the pair's row from its link
    insert when it asks for the row lock. With FOR UPDATE, each would wait for
    the other's key share lock."""
    _persist(
        db_session,
        pair,
        [_node(pair.raw_id("C1")), _node(pair.raw_id("C2"))],
        backfill=None,
    )
    node_ids = dict(
        db_session.execute(
            select(HierarchyNode.raw_node_id, HierarchyNode.id).where(
                HierarchyNode.raw_node_id.in_([pair.raw_id("C1"), pair.raw_id("C2")])
            )
        )
        .tuples()
        .all()
    )
    connector_id = pair.cc_pair.connector_id
    credential_id = pair.cc_pair.credential_id
    db_session.execute(
        text(
            "DELETE FROM hierarchy_node_by_connector_credential_pair "
            "WHERE connector_id = :connector_id AND credential_id = :credential_id"
        ),
        {"connector_id": connector_id, "credential_id": credential_id},
    )
    db_session.commit()

    def link(session: Session, name: str) -> None:
        # A wrong lock mode fails the test here, and does not hang it.
        session.execute(text("SET LOCAL lock_timeout = '10s'"))
        upsert_hierarchy_node_cc_pair_entries(
            session,
            [node_ids[pair.raw_id(name)]],
            connector_id,
            credential_id,
            commit=False,
        )

    errors: list[Exception] = []
    second_linked = threading.Event()
    first_requested = threading.Event()

    def second_writer() -> None:
        try:
            with get_session_with_current_tenant() as other_session:
                link(other_session, "C2")
                second_linked.set()
                first_requested.wait(timeout=30)
                request_new_parent_backfill__no_commit(
                    other_session, connector_id, credential_id, [pair.raw_id("C2")]
                )
                other_session.commit()
        except Exception as e:
            errors.append(e)
            second_linked.set()

    # The thread needs the tenant context of the test.
    thread = threading.Thread(
        target=contextvars.copy_context().run, args=(second_writer,)
    )
    link(db_session, "C1")
    thread.start()
    assert second_linked.wait(timeout=30)
    request_new_parent_backfill__no_commit(
        db_session, connector_id, credential_id, [pair.raw_id("C1")]
    )
    first_requested.set()
    db_session.commit()
    thread.join(timeout=30)

    assert not thread.is_alive()
    assert errors == []
    assert sorted(parent_ids or [] for parent_ids in _parent_ids(db_session, pair)) == [
        [pair.raw_id("C1")],
        [pair.raw_id("C2")],
    ]
