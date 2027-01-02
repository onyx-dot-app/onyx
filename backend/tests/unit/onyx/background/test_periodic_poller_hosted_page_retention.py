from unittest.mock import MagicMock, patch

from onyx.background.celery.tasks.beat_schedule import beat_task_templates
from onyx.background.periodic_poller import (
    _build_periodic_tasks,
    _run_hosted_page_retention,
)
from onyx.configs.constants import OnyxCeleryTask
from shared_configs.contextvars import CURRENT_TENANT_ID_CONTEXTVAR


def test_hosted_page_retention_always_runs_at_the_beat_interval() -> None:
    [task_def] = [
        t for t in _build_periodic_tasks() if t.name == "hosted-page-retention"
    ]
    [template] = [
        template
        for template in beat_task_templates
        if template["task"] == OnyxCeleryTask.CHECK_FOR_UNUSED_HOSTED_PAGES
    ]

    assert task_def.run_fn is _run_hosted_page_retention
    assert task_def.interval_seconds == template["schedule"].total_seconds()


@patch("onyx.background.celery.tasks.hosted_pages.tasks.check_for_unused_hosted_pages")
def test_hosted_page_retention_runs_the_task_for_the_poller_tenant(
    mock_task: MagicMock,
) -> None:
    token = CURRENT_TENANT_ID_CONTEXTVAR.set("tenant_1")
    try:
        _run_hosted_page_retention()
    finally:
        CURRENT_TENANT_ID_CONTEXTVAR.reset(token)

    mock_task.run.assert_called_once_with(tenant_id="tenant_1")
