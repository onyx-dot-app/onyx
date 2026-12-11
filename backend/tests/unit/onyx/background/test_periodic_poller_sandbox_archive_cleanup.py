from unittest.mock import patch

from onyx.background import periodic_poller
from shared_configs.contextvars import CURRENT_TENANT_ID_CONTEXTVAR


def test_sandbox_archive_cleanup_runs_without_celery() -> None:
    tasks = {t.name: t for t in periodic_poller._build_periodic_tasks()}
    token = CURRENT_TENANT_ID_CONTEXTVAR.set("tenant_1")
    try:
        with (
            patch.dict(periodic_poller._BACKGROUND_THREADS, clear=True),
            patch(
                "onyx.background.celery.tasks.sandbox.tasks.clean_up_sandbox_archives_task"
            ) as task,
        ):
            tasks["sandbox-archive-cleanup"].run_fn()
            for thread in periodic_poller._BACKGROUND_THREADS.values():
                thread.join(10)
    finally:
        CURRENT_TENANT_ID_CONTEXTVAR.reset(token)

    task.run.assert_called_once_with(tenant_id="tenant_1")
