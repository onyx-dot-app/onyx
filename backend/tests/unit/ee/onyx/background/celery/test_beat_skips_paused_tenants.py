"""The cloud beat fan-out skips gated tenants and playground tenants in their
read-only week, except for the cleanup tasks that ask for every tenant."""

from unittest.mock import MagicMock, patch

import pytest

from ee.onyx.background.celery.tasks.cloud import tasks as cloud_tasks

TENANTS = ["t_open", "t_gated", "t_read_only"]


def _dispatched(skip_gated: bool) -> list[str]:
    app = MagicMock()
    with (
        patch.object(cloud_tasks, "get_redis_client", return_value=MagicMock()),
        patch.object(cloud_tasks.cloud_beat_task_generator, "app", app),
        patch.object(cloud_tasks, "get_all_tenant_ids", return_value=list(TENANTS)),
        patch.object(
            cloud_tasks,
            "get_paused_tenants",
            return_value={"t_gated", "t_read_only"},
        ),
        patch.object(cloud_tasks, "get_deleting_tenants", return_value=set()),
    ):
        cloud_tasks.cloud_beat_task_generator.run(
            task_name="test_task",  # ty: ignore[invalid-argument-type]
            skip_gated=skip_gated,  # ty: ignore[invalid-argument-type]
        )
    return [c.kwargs["kwargs"]["tenant_id"] for c in app.send_task.call_args_list]


@pytest.mark.parametrize(
    "skip_gated,expected",
    [(True, ["t_open"]), (False, TENANTS)],
    ids=["periodic task", "cleanup task"],
)
def test_paused_tenants_get_only_cleanup(skip_gated: bool, expected: list[str]) -> None:
    assert _dispatched(skip_gated) == expected
