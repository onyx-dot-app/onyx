"""Playground emails sent from Celery: the next-day emails to refused sign-ups,
and the trial emails to each workspace creator."""

from datetime import datetime, timezone
from time import monotonic

from celery import shared_task

from ee.onyx.server.playground_emails.sending import PLAYGROUND_EMAILS_ON
from ee.onyx.server.playground_emails.signups import tell_refused_signups
from ee.onyx.server.playground_emails.trial_emails import (
    TRIAL_EMAILS,
    trial_email_fields,
)
from ee.onyx.server.tenants.usage_limit_cache import cached_tenant_usage_limit_state
from onyx.background.celery.apps.app_base import task_logger
from onyx.cache.interface import CacheLockAcquisitionError
from onyx.cache.locks import cache_shared_lock
from onyx.configs.constants import OnyxCeleryTask, OnyxRedisLocks
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.users import fetch_user_by_id
from onyx.server.features.lifecycle_emails.engine import (
    lifecycle_emails_due,
    run_lifecycle_emails,
)
from onyx.server.features.lifecycle_emails.models import Period
from onyx.server.features.playground_onboarding.store import load_onboarding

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


@shared_task(name=OnyxCeleryTask.PLAYGROUND_SEND_DUE_EMAIL, ignore_result=True)
def playground_send_due_email(*, tenant_id: str) -> None:
    """Sends the workspace creator the trial email that is due now, if any.
    The trial is the period; most runs stop at the stored next check."""
    if not PLAYGROUND_EMAILS_ON:
        return
    onboarding = load_onboarding()
    if onboarding is None:
        return
    trial = cached_tenant_usage_limit_state(tenant_id)
    if trial.trial_start is None or trial.trial_end is None:
        return
    # The trial dates are part of the stored check, so an extension is looked
    # at on the next run.
    period = Period(start=trial.trial_start, end=trial.trial_end)
    now = datetime.now(timezone.utc)
    if not lifecycle_emails_due(onboarding.owner_user_id, TRIAL_EMAILS, period, now):
        return
    with get_session_with_current_tenant() as db_session:
        creator = fetch_user_by_id(db_session, onboarding.owner_user_id)
        if creator is None or not creator.is_active:
            return
        try:
            sent = run_lifecycle_emails(
                db_session,
                creator,
                TRIAL_EMAILS,
                period,
                now,
                trial_email_fields(creator, period.end, trial.delete_at),
            )
        except Exception:
            task_logger.exception("Playground trial email failed: tenant=%s", tenant_id)
            return
    if sent:
        task_logger.info("Playground trial email sent: %s tenant=%s", sent, tenant_id)
