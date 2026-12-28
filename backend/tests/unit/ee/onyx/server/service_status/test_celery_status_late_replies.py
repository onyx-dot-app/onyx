"""A worker that answers `stats` but misses a later inspect call."""

from typing import Any
from unittest.mock import MagicMock

from ee.onyx.server.service_status.celery_status import _read_workers


def _app(
    stats: dict[str, Any], active_queues: dict[str, list[dict[str, str]]]
) -> MagicMock:
    inspect = MagicMock()
    inspect.stats.return_value = stats
    inspect.active_queues.return_value = active_queues
    inspect.active.return_value = {}
    inspect.reserved.return_value = {}
    app = MagicMock()
    app.control.inspect.return_value = inspect
    return app


def test_a_worker_that_misses_active_queues_has_unknown_queues() -> None:
    app = _app(
        stats={
            "light@a": {"pool": {"max-concurrency": 4}},
            "heavy@b": {"pool": {"max-concurrency": 1}},
        },
        active_queues={"light@a": [{"name": "vespa_metadata_sync"}]},
    )

    workers = {worker.name: worker for worker in _read_workers(app)}

    assert workers["light@a"].queues_known
    assert workers["light@a"].queues == ["vespa_metadata_sync"]
    assert not workers["heavy@b"].queues_known
    assert workers["heavy@b"].queues == []


def test_follow_up_calls_go_only_to_the_workers_that_answered_stats() -> None:
    app = _app(stats={"light@a": {"pool": {}}}, active_queues={})

    _read_workers(app)

    follow_up = app.control.inspect.call_args_list[-1]
    assert follow_up.kwargs["destination"] == ["light@a"]
