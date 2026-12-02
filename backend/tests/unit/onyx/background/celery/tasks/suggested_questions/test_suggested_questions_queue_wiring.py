"""Guards the transport seam of suggested-question runs: the light worker,
which consumes the suggested_questions queue, must register both tasks.
backend/lint/check_celery_queue_consumers.py checks that it consumes the
queue."""

from onyx.configs.app_configs import DISABLE_VECTOR_DB
from onyx.configs.constants import OnyxCeleryTask


def test_the_light_worker_registers_both_tasks() -> None:
    # Consuming the queue is moot if autodiscovery does not register the tasks:
    # the worker would reject them as unknown.
    from onyx.background.celery.apps.light import celery_app

    celery_app.loader.import_default_modules()
    registered = set(celery_app.tasks.keys())
    tasks = {
        OnyxCeleryTask.GENERATE_SUGGESTED_QUESTIONS_POOL,
        OnyxCeleryTask.GENERATE_SUGGESTED_QUESTIONS_FOR_USER,
    }
    if DISABLE_VECTOR_DB:
        # The runs search the index, so they are left out without one.
        assert not tasks & registered
    else:
        assert tasks <= registered
