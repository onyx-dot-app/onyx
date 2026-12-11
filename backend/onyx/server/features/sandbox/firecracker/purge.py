"""Delete hooks for harness sandboxes.

Onyx calls these after a chat session, a user or a tenant is deleted. They
do nothing unless a harness backend is on (Firecracker or the container
backend), and they never raise: a failure is logged. They
call the `HarnessSandbox` purge methods of `get_harness_sandbox()`, which
purge on every backend that is on. The heavy client stack loads only when
enabled.

- Session: its save archive, its directory on the running sandbox and its
  exec records.
- Sandbox (user or tenant delete): the sandbox is stopped (its disk goes
  with it), and every save archive and record of the sandbox goes.
- Chat retention: each saved session that retention no longer keeps is
  purged as on session delete.
- Browser profile TTL: a profile whose last save is older than
  `SANDBOX_BROWSER_PROFILE_TTL_DAYS` is cleared as on "clear browser data".
"""

import random
import time
from uuid import UUID

from onyx.microvm.configs import HARNESS_SANDBOX_CONFIGURED
from onyx.utils.logger import setup_logger
from onyx.utils.threadpool_concurrency import start_thread_with_context
from shared_configs.contextvars import get_current_tenant_id

logger = setup_logger()


def purge_harness_session(
    sandbox_id: UUID, session_id: UUID, *, retention: bool = False
) -> None:
    if not HARNESS_SANDBOX_CONFIGURED:
        return
    try:
        from onyx.server.features.sandbox.harness_factory import (
            get_harness_sandbox,
        )

        get_harness_sandbox().purge_session(
            tenant_id=get_current_tenant_id(),
            sandbox_id=sandbox_id,
            session_id=session_id,
            retention=retention,
        )
    except Exception:
        logger.exception(
            "sandbox_fc_session_purge_failed sandbox=%s session=%s",
            sandbox_id,
            session_id,
        )


def purge_deleted_chat_sessions(user_id: UUID, session_ids: list[UUID]) -> None:
    """After a delete of a user's chat sessions, hard or soft: no one can
    restore a deleted chat. A delete of one chat purges before it returns; a
    delete of many purges in the background, since each purge can wait for a
    VM call."""
    if not HARNESS_SANDBOX_CONFIGURED or not session_ids:
        return

    def purge_sessions() -> None:
        try:
            from onyx.db.engine.sql_engine import get_session_with_current_tenant
            from onyx.db.sandbox import (
                get_sandbox_id_by_user_id,
            )

            with get_session_with_current_tenant() as db_session:
                sandbox_id = get_sandbox_id_by_user_id(db_session, user_id)
        except Exception:
            logger.exception("sandbox_fc_chat_purge_failed user=%s", user_id)
            return
        if sandbox_id is not None:
            for session_id in session_ids:
                purge_harness_session(sandbox_id, session_id)

    if len(session_ids) == 1:
        purge_sessions()
    else:
        start_thread_with_context(
            target=purge_sessions, name="fc-session-purge", daemon=True
        )


def purge_harness_sandboxes(sandbox_ids: list[UUID]) -> None:
    """Purge each sandbox and the sessions that its saved-session index
    names."""
    if not HARNESS_SANDBOX_CONFIGURED or not sandbox_ids:
        return
    tenant_id = get_current_tenant_id()
    try:
        from onyx.server.features.sandbox.harness_factory import (
            get_harness_sandbox,
        )

        sandbox = get_harness_sandbox()
    except Exception:
        logger.exception("sandbox_fc_sandbox_purge_failed: no harness sandbox")
        return
    for sandbox_id in sandbox_ids:
        try:
            sandbox.purge_sandbox(tenant_id=tenant_id, sandbox_id=sandbox_id)
        except Exception:
            logger.exception("sandbox_fc_sandbox_purge_failed sandbox=%s", sandbox_id)


def purge_expired_harness_sessions(limit: int, deadline: float) -> None:
    """Purge at most `limit` saved sessions whose chat session is gone,
    until `deadline` (monotonic). The next run takes the rest. Run after the
    retention deletes commit."""
    if not HARNESS_SANDBOX_CONFIGURED:
        return
    # The scan gets half the time, so the purges always get the rest.
    scan_deadline = time.monotonic() + (deadline - time.monotonic()) / 2
    try:
        from onyx.cache.factory import get_cache_backend
        from onyx.db.engine.sql_engine import get_session_with_current_tenant
        from onyx.db.sandbox import (
            get_all_sandbox_ids,
            get_retained_session_ids,
        )
        from onyx.server.features.sandbox.firecracker.harness_state import (
            SAVED_SESSIONS_PREFIX,
            clear_retention_mark,
            get_ids,
        )
        from onyx.server.features.sandbox.firecracker.session_saves import (
            session_save_lock,
        )

        tenant_cache = get_cache_backend(tenant_id=get_current_tenant_id())
        expired: list[tuple[UUID, UUID]] = []
        with get_session_with_current_tenant() as db_session:
            for sandbox_id in get_all_sandbox_ids(db_session):
                if time.monotonic() >= scan_deadline:
                    break
                saved = [
                    UUID(i)
                    for i in get_ids(tenant_cache, SAVED_SESSIONS_PREFIX, sandbox_id)
                ]
                kept = get_retained_session_ids(db_session, saved)
                expired += [(sandbox_id, s) for s in saved if s not in kept]
    except Exception:
        logger.exception("sandbox_fc_retention_purge_failed")
        return
    # Random order: saves whose purge keeps failing cannot block the rest.
    random.shuffle(expired)
    for sandbox_id, session_id in expired[:limit]:
        if time.monotonic() >= deadline:
            return
        # A session used again since the scan keeps its save.
        try:
            with get_session_with_current_tenant() as db_session:
                if get_retained_session_ids(db_session, [session_id]):
                    continue
        except Exception:
            logger.exception("sandbox_fc_retention_check_failed session=%s", session_id)
            continue
        purge_harness_session(sandbox_id, session_id, retention=True)
        # Unlike a delete, the session can be opened again: let it save new
        # work. Only with no save in flight, which could bring back the
        # purged files; otherwise the mark expires on its own.
        try:
            with session_save_lock(tenant_cache, session_id) as no_save_runs:
                if no_save_runs:
                    clear_retention_mark(tenant_cache, session_id)
        except Exception:
            logger.exception(
                "sandbox_fc_purge_mark_clear_failed session=%s", session_id
            )


def purge_expired_browser_profiles(ttl_days: int, deadline: float) -> None:
    """Clear each browser profile (the session named by the sandbox ID)
    whose last save is older than `ttl_days`, until `deadline` (monotonic).
    0 days keeps every profile."""
    if not HARNESS_SANDBOX_CONFIGURED or ttl_days <= 0:
        return
    tenant_id = get_current_tenant_id()
    try:
        from onyx.cache.factory import get_cache_backend
        from onyx.db.engine.sql_engine import get_session_with_current_tenant
        from onyx.db.sandbox import get_all_sandbox_ids
        from onyx.server.features.sandbox.firecracker.harness_state import (
            get_session_save,
        )
        from onyx.server.features.sandbox.harness_factory import (
            get_harness_sandbox,
        )
        from onyx.server.features.sandbox.models import HarnessSandboxRef

        tenant_cache = get_cache_backend(tenant_id=tenant_id)
        with get_session_with_current_tenant() as db_session:
            sandbox_ids = get_all_sandbox_ids(db_session)
        sandbox = get_harness_sandbox()
    except Exception:
        logger.exception("sandbox_fc_profile_ttl_purge_failed")
        return
    cutoff = time.time() - ttl_days * 24 * 60 * 60
    random.shuffle(sandbox_ids)
    for sandbox_id in sandbox_ids:
        if time.monotonic() >= deadline:
            return
        try:
            save = get_session_save(tenant_cache, sandbox_id)
            if save is None or save.file_id is None or save.saved_at >= cutoff:
                continue
            if sandbox.clear_browser_data(
                HarnessSandboxRef(
                    tenant_id=tenant_id, sandbox_id=sandbox_id, session_id=sandbox_id
                ),
                older_than=cutoff,
            ):
                logger.info("sandbox_fc_profile_expired sandbox=%s", sandbox_id)
        except Exception:
            logger.exception(
                "sandbox_fc_profile_ttl_purge_failed sandbox=%s", sandbox_id
            )


def purge_harness_sandboxes_in_background(sandbox_ids: list[UUID]) -> None:
    """For sync callers that may run on an event loop: a purge can wait a
    minute for the sandbox lock and the VM stop."""
    if not HARNESS_SANDBOX_CONFIGURED or not sandbox_ids:
        return
    start_thread_with_context(
        target=purge_harness_sandboxes,
        name="fc-sandbox-purge",
        daemon=True,
        args=(sandbox_ids,),
    )
