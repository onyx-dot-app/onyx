from datetime import timedelta

from onyx.background.celery.tasks.beat_schedule import beat_task_templates
from onyx.configs.constants import OnyxCeleryTask


def test_the_cleanup_runs_between_two_restarts_of_beat() -> None:
    """Each start of beat restarts the interval of every entry, so an install
    that restarts more often than the interval never runs the task."""
    [template] = [
        template
        for template in beat_task_templates
        if template["task"] == OnyxCeleryTask.CLEANUP_STALE_DRAFT_CREDENTIALS
    ]
    assert template["schedule"] <= timedelta(hours=1)
