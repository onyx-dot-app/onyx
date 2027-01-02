from onyx.background.celery.tasks.beat_schedule import beat_task_templates
from onyx.configs.constants import (
    CELERY_WORKER_QUEUES,
    OnyxCeleryQueues,
    OnyxCeleryTask,
    OnyxCeleryWorker,
)


def test_beat_sends_the_retention_check_to_a_queue_of_the_primary_worker() -> None:
    [template] = [
        template
        for template in beat_task_templates
        if template["task"] == OnyxCeleryTask.CHECK_FOR_UNUSED_HOSTED_PAGES
    ]
    assert template["options"]["queue"] == OnyxCeleryQueues.PRIMARY
    assert OnyxCeleryQueues.PRIMARY in CELERY_WORKER_QUEUES[OnyxCeleryWorker.PRIMARY]


def test_the_primary_worker_registers_the_retention_check() -> None:
    # A module that is missing from the worker's autodiscover list is never
    # registered, and the worker then rejects the task as unknown.
    from onyx.background.celery.apps.primary import celery_app

    celery_app.loader.import_default_modules()
    assert OnyxCeleryTask.CHECK_FOR_UNUSED_HOSTED_PAGES in celery_app.tasks
