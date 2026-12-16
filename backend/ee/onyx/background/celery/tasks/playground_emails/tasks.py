"""Playground emails sent from Celery."""

from time import monotonic

from celery import shared_task

from ee.onyx.server.playground_emails.sending import PLAYGROUND_EMAILS_ON
from ee.onyx.server.playground_emails.signups import tell_refused_signups
from onyx.background.celery.apps.app_base import task_logger
from onyx.cache.interface import CacheLockAcquisitionError
from onyx.cache.locks import cache_shared_lock
from onyx.configs.constants import OnyxCeleryTask, OnyxRedisLocks

_LOCK_TIMEOUT_S = 30 * 60
# The run stops this long before the lock expires, so its last send ends while
# the lock still holds.
_LOCK_MARGIN_S = 5 * 60


@shared_task(
    name=OnyxCeleryTask.CLOUD_PLAYGROUND_TELL_REFUSED_SIGNUPS, ignore_result=True
)
def tell_refused_signups_task() -> None:
    """Emails the people the daily cap refused that workspaces are available.
    The pool task sends it after a refill; one run at a time."""
    if not PLAYGROUND_EMAILS_ON:
        return
    try:
        with cache_shared_lock(
            lock_name=OnyxRedisLocks.PLAYGROUND_SIGNUPS_OPEN_EMAIL_LOCK,
            max_time_lock_held_s=_LOCK_TIMEOUT_S,
            wait_for_lock_s=0,
            logger=task_logger,
        ):
            told = tell_refused_signups(
                deadline=monotonic() + _LOCK_TIMEOUT_S - _LOCK_MARGIN_S
            )
    except CacheLockAcquisitionError:
        return
    if told.failed:
        task_logger.warning(
            "Playground sign-ups-open emails: sent=%d failed=%d last_error=%s",
            told.sent,
            told.failed,
            told.last_error,
        )
    elif told.sent:
        task_logger.info("Playground sign-ups-open emails: sent=%d", told.sent)
