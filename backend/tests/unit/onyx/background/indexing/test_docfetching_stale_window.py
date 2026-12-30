"""Unit tests for stale poll_range_end guard in docfetching."""

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from onyx.background.indexing import run_docfetching
from onyx.background.indexing.run_docfetching import (
    _resolve_incremental_window_end,
    connector_document_extraction,
)
from onyx.configs.constants import DocumentSource
from onyx.db.enums import AccessType, IndexingMode, IndexingStatus, IndexModelStatus

_RUN_DOCFETCHING = "onyx.background.indexing.run_docfetching"


def _make_attempt(
    *,
    attempt_id: int = 1,
    status: IndexingStatus = IndexingStatus.FAILED,
    poll_range_end: datetime | None = None,
    from_beginning: bool = False,
) -> MagicMock:
    attempt = MagicMock()
    attempt.id = attempt_id
    attempt.status = status
    attempt.poll_range_end = poll_range_end
    attempt.from_beginning = from_beginning
    return attempt


def test_resolve_incremental_window_end_reuses_valid_failed_window() -> None:
    window_start = datetime(2026, 11, 15, tzinfo=timezone.utc)
    reusable_end = datetime(2026, 11, 16, tzinfo=timezone.utc)
    prev = _make_attempt(status=IndexingStatus.FAILED, poll_range_end=reusable_end)

    window_end, stale = _resolve_incremental_window_end(
        window_start=window_start,
        most_recent_attempt=prev,
        config_changed_since_last_attempt=False,
        from_beginning=False,
        cc_pair_id=41,
    )

    assert window_end == reusable_end
    assert stale is False


@pytest.mark.parametrize(
    "offset",
    [timedelta(days=-50), timedelta(seconds=0)],
)
def test_resolve_incremental_window_end_rejects_stale_or_empty_window(
    offset: timedelta,
) -> None:
    window_start = datetime(2026, 11, 15, 20, 0, tzinfo=timezone.utc)
    stale_end = window_start + offset
    prev = _make_attempt(status=IndexingStatus.FAILED, poll_range_end=stale_end)

    started_at = datetime.now(tz=timezone.utc)
    window_end, stale = _resolve_incremental_window_end(
        window_start=window_start,
        most_recent_attempt=prev,
        config_changed_since_last_attempt=False,
        from_beginning=False,
        cc_pair_id=41,
    )

    assert stale is True
    assert window_end >= started_at
    assert window_end > window_start


def test_resolve_incremental_window_end_ignores_previous_end_when_from_beginning() -> (
    None
):
    window_start = datetime(2020, 1, 1, tzinfo=timezone.utc)
    old_failed_end = datetime(2026, 9, 25, tzinfo=timezone.utc)
    prev = _make_attempt(status=IndexingStatus.FAILED, poll_range_end=old_failed_end)

    started_at = datetime.now(tz=timezone.utc)
    window_end, stale = _resolve_incremental_window_end(
        window_start=window_start,
        most_recent_attempt=prev,
        config_changed_since_last_attempt=False,
        from_beginning=True,
        cc_pair_id=41,
    )

    assert stale is False
    assert window_end >= started_at


def test_connector_document_extraction_drops_checkpoint_on_stale_poll_range_end() -> (
    None
):
    last_success_end = datetime(2026, 11, 15, 20, 21, tzinfo=timezone.utc)
    stale_failed_end = datetime(2026, 9, 25, 4, 12, tzinfo=timezone.utc)

    connector_obj = SimpleNamespace(
        source=DocumentSource.GONG,
        indexing_start=None,
        connector_specific_config={},
    )
    cc_pair = SimpleNamespace(
        id=41,
        indexing_trigger=IndexingMode.UPDATE,
        last_successful_index_time=last_success_end,
        access_type=AccessType.PUBLIC,
        connector=connector_obj,
        credential=SimpleNamespace(id=1),
    )
    search_settings = SimpleNamespace(id=1, status=IndexModelStatus.PRESENT)
    index_attempt = SimpleNamespace(
        id=15478,
        connector_credential_pair=cc_pair,
        connector_credential_pair_id=41,
        search_settings=search_settings,
        search_settings_id=1,
        is_backfill=False,
        backfill_parent_raw_node_ids=None,
        from_beginning=False,
        connector_config_override=None,
        poll_range_start=None,
        poll_range_end=None,
        connector_config_hash=None,
        celery_task_id="task-1",
    )
    most_recent_attempt = SimpleNamespace(
        id=15477,
        status=IndexingStatus.FAILED,
        poll_range_end=stale_failed_end,
        connector_config_hash=None,
        uses_conversion_stage=False,
        total_batches=2,
    )

    fake_session = MagicMock()

    @contextmanager
    def _fake_session_ctx() -> Any:
        yield fake_session

    batch_storage = MagicMock()
    connector_runner = MagicMock()
    connector_runner.connector.build_dummy_checkpoint.return_value = MagicMock(
        has_more=False
    )

    with (
        patch(f"{_RUN_DOCFETCHING}.get_session_with_current_tenant", _fake_session_ctx),
        patch(f"{_RUN_DOCFETCHING}.get_index_attempt", return_value=index_attempt),
        patch(
            f"{_RUN_DOCFETCHING}.get_document_batch_storage",
            return_value=batch_storage,
        ),
        patch(f"{_RUN_DOCFETCHING}.mark_ccpair_with_indexing_trigger"),
        patch(
            f"{_RUN_DOCFETCHING}.select_docprocessing_priority",
            return_value=run_docfetching.OnyxCeleryPriority.MEDIUM,
        ),
        patch(
            f"{_RUN_DOCFETCHING}.get_recent_completed_attempts_for_cc_pair",
            return_value=[most_recent_attempt],
        ),
        patch(
            f"{_RUN_DOCFETCHING}.get_last_successful_attempt_poll_range_end",
            return_value=last_success_end.timestamp(),
        ),
        patch(
            f"{_RUN_DOCFETCHING}._get_connector_runner", return_value=connector_runner
        ),
        patch(
            f"{_RUN_DOCFETCHING}.connector_uses_conversion_stage", return_value=False
        ),
        patch(f"{_RUN_DOCFETCHING}.get_latest_valid_checkpoint") as mock_get_ckpt,
        patch(f"{_RUN_DOCFETCHING}.reissue_old_batches") as mock_reissue,
        patch(f"{_RUN_DOCFETCHING}.MemoryTracer"),
        patch(f"{_RUN_DOCFETCHING}.get_redis_client"),
        patch(f"{_RUN_DOCFETCHING}.ensure_source_node_exists"),
        patch(f"{_RUN_DOCFETCHING}.reap_prior_attempt_staged_files"),
        patch(f"{_RUN_DOCFETCHING}.save_checkpoint"),
        patch(f"{_RUN_DOCFETCHING}.IndexingCoordination.set_total_batches"),
    ):
        started_at = datetime.now(tz=timezone.utc)
        connector_document_extraction(
            app=MagicMock(),
            index_attempt_id=index_attempt.id,
            cc_pair_id=41,
            search_settings_id=1,
            tenant_id="public",
        )

    assert index_attempt.poll_range_start is not None
    assert index_attempt.poll_range_end is not None
    assert index_attempt.poll_range_end >= started_at
    assert index_attempt.poll_range_end > index_attempt.poll_range_start
    batch_storage.cleanup_all_batches.assert_called_once()
    connector_runner.connector.build_dummy_checkpoint.assert_called_once()
    mock_get_ckpt.assert_not_called()
    mock_reissue.assert_not_called()
