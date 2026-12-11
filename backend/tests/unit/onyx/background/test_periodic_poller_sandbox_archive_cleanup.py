from unittest.mock import MagicMock, patch

from onyx.background import periodic_poller
from onyx.background.periodic_poller import _build_periodic_tasks
from shared_configs.contextvars import CURRENT_TENANT_ID_CONTEXTVAR


def test_sandbox_archive_cleanup_runs_without_celery() -> None:
    tasks = {t.name: t for t in _build_periodic_tasks()}
    assert "sandbox-archive-cleanup" in tasks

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


def test_a_running_sandbox_archive_cleanup_is_not_started_again() -> None:
    alive = MagicMock()
    alive.is_alive.return_value = True
    with (
        patch.dict(
            periodic_poller._BACKGROUND_THREADS, {"sandbox-archive-cleanup": alive}
        ),
        patch(
            "onyx.background.celery.tasks.sandbox.tasks.clean_up_sandbox_archives_task"
        ) as task,
    ):
        periodic_poller._run_sandbox_archive_cleanup()

    task.run.assert_not_called()
