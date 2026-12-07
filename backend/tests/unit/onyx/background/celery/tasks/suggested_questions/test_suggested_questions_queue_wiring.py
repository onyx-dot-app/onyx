"""Guards the transport seam of suggested-question runs: the light worker
consumes the suggested_questions queue and registers both tasks."""

from onyx.configs.app_configs import DISABLE_VECTOR_DB
from onyx.configs.constants import (
    CELERY_WORKER_QUEUES,
    OnyxCeleryQueues,
    OnyxCeleryTask,
    OnyxCeleryWorker,
)


def test_the_light_worker_consumes_the_queue() -> None:
    assert (
        OnyxCeleryQueues.SUGGESTED_QUESTIONS
        in CELERY_WORKER_QUEUES[OnyxCeleryWorker.LIGHT]
    )


def test_the_light_worker_registers_both_tasks() -> None:
    from onyx.background.celery.apps.light import celery_app

    celery_app.loader.import_default_modules()
    registered = set(celery_app.tasks.keys())
    tasks = {
        OnyxCeleryTask.GENERATE_SUGGESTED_QUESTIONS_POOL,
        OnyxCeleryTask.GENERATE_SUGGESTED_QUESTIONS_FOR_USER,
    }
    if DISABLE_VECTOR_DB:
        assert not tasks & registered
    else:
        assert tasks <= registered
