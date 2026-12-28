import os
from collections.abc import Sequence
from datetime import datetime, timedelta, timezone
from time import monotonic
from typing import Final
from uuid import UUID

from fastapi import BackgroundTasks

from onyx.cache.factory import get_cache_backend
from onyx.cache.interface import CacheLock, CacheLockLostError
from onyx.configs.app_configs import DISABLE_VECTOR_DB
from onyx.configs.constants import (
    OnyxCeleryPriority,
    OnyxCeleryQueues,
    OnyxCeleryTask,
)
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.marketplace import (
    apply_marketplace_sync__no_commit,
    clear_marketplace_push__no_commit,
    get_github_marketplace,
    get_marketplace_pushed_at,
    get_synced_plugins,
    list_marketplaces_due_for_sync,
    record_marketplace_error__no_commit,
    synced_plugin_ids,
)
from onyx.db.users import fetch_user_by_id
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.file_store.file_store import get_default_file_store
from onyx.file_store.staging import delete_files_best_effort
from onyx.integrations.github_auth import github_authorization_for
from onyx.skills.ingest import store_version_content
from onyx.skills.limits import SKILL_WRITE_MAX_BYTES
from onyx.skills.marketplace.compare import entry_result
from onyx.skills.marketplace.models import (
    BlockedPlugin,
    CompleteMarketplace,
    CurrentSyncedPlugin,
    LocalPlugin,
    MarketplaceEntryResult,
    MarketplaceEntryStatus,
    MarketplaceReasonCode,
    MarketplaceSyncResult,
    MarketplaceSyncStatus,
    ReadBudget,
    ReadyEntry,
    ReadyPlugin,
    RemotePlugin,
    UnsupportedPlugin,
)
from onyx.skills.marketplace.provider import (
    GitHubMarketplaceAdapter,
    marketplace_config,
)
from onyx.skills.marketplace.reader import (
    Heartbeat,
    build_entries,
    no_heartbeat,
    read_marketplace_archive,
)
from onyx.skills.models import PluginVersionContent
from onyx.utils.github import GITHUB_REPOSITORY_NOT_FOUND
from onyx.utils.logger import setup_logger
from shared_configs.contextvars import (
    CURRENT_TENANT_ID_CONTEXTVAR,
    get_current_tenant_id,
)

logger = setup_logger()


def _load_marketplace_resync_interval() -> timedelta | None:
    raw = os.environ.get("MARKETPLACE_RESYNC_INTERVAL_HOURS", "24")
    try:
        interval = timedelta(hours=int(raw))
        if interval > timedelta(0):
            return interval
    except (ValueError, OverflowError):
        pass
    logger.error(
        "MARKETPLACE_RESYNC_INTERVAL_HOURS must be a positive integer within "
        "the supported duration range. Scheduled marketplace syncs are disabled."
    )
    return None


# A short lease that each sync step renews, so a dead worker frees it soon.
SYNC_LOCK_TIMEOUT_SECONDS: Final = 5 * 60
# Celery thread pools do not enforce time limits, so the heartbeat stops a
# sync that runs past this, for example on a download that hangs.
SYNC_MAX_SECONDS: Final = 30 * 60
# The time a fetch batch build leaves for the apply before SYNC_MAX_SECONDS.
SYNC_APPLY_RESERVE_SECONDS: Final = 2 * 60
SYNC_BUDGET: Final = ReadBudget(
    max_bytes=SKILL_WRITE_MAX_BYTES,
    seconds=SYNC_MAX_SECONDS - 10 * 60,
    build_seconds=SYNC_MAX_SECONDS - SYNC_APPLY_RESERVE_SECONDS,
)
SYNC_TASK_EXPIRES_SECONDS: Final = 60 * 60
# A queued sync that no worker takes stops blocking new requests after this.
# The task can still run later; the lock keeps the runs one at a time.
SYNC_QUEUED_SECONDS: Final = 5 * 60
# How old a GitHub marketplace's last sync is before the beat check syncs it.
MARKETPLACE_RESYNC_INTERVAL: Final = _load_marketplace_resync_interval()
LOGIN_GONE_ERROR: Final = (
    "The login user of this marketplace is gone. Replace the login."
)
SYNC_FAILED_ERROR: Final = "The sync failed. Try again."
SYNC_TIMEOUT_ERROR: Final = (
    f"The sync took longer than {SYNC_MAX_SECONDS // 60} minutes and stopped. "
    "Try again."
)
SYNC_CONTINUE_FAILED_ERROR: Final = (
    "Onyx could not start the next sync. Sync again to add the other plugins."
)
_BUNDLE_CLEANUP = "marketplace bundle cleanup"
SYNC_LIMIT_REASON: Final = (
    "This sync reached its size or time limit before this plugin. "
    "Sync again to add or update it."
)


def _record_failure(marketplace_id: UUID, error: str) -> MarketplaceSyncResult:
    with get_session_with_current_tenant() as db_session:
        record_marketplace_error__no_commit(marketplace_id, error, db_session)
        db_session.commit()
    return MarketplaceSyncResult(status=MarketplaceSyncStatus.FAILED)


def sync_marketplace(
    marketplace_id: UUID, lock: CacheLock | None = None, *, full: bool
) -> MarketplaceSyncResult:
    """Reads the entries in catalog order within ``SYNC_BUDGET`` and applies
    them all at once. Entries past the budget are blocked with SYNC_LIMIT and
    keep their plugins. Unless ``full``, an entry whose stored result is from
    this marketplace commit, was not deferred, and, when ready, still has its
    plugin keeps it unread; a remote entry that tracks a branch keeps it too,
    so a chain of runs moves on. A user's sync is ``full`` and reads every
    entry."""
    started = monotonic()
    with get_session_with_current_tenant() as db_session:
        marketplace = get_github_marketplace(marketplace_id, db_session)
        if marketplace is None:
            raise OnyxError(OnyxErrorCode.NOT_FOUND, "Marketplace not found.")
        login_user = (
            fetch_user_by_id(db_session, marketplace.login_user_id)
            if marketplace.login_user_id is not None
            else None
        )
        if login_user is None or not login_user.is_active:
            return _record_failure(marketplace_id, LOGIN_GONE_ERROR)
        authorization = github_authorization_for(login_user.id, db_session)
        config = marketplace_config(marketplace)
        adapter = GitHubMarketplaceAdapter(config, authorization)
        plugin_ids = synced_plugin_ids(marketplace_id, db_session)
        stored_revision = marketplace.last_synced_revision
        previous = [
            MarketplaceEntryResult.from_stored(item)
            for item in marketplace.last_sync_result or []
        ]
        login_user_id = login_user.id
        login_email = login_user.email
        db_session.expunge(login_user)

    heartbeat = _lock_heartbeat(marketplace_id, lock, started)
    staged: dict[str, PluginVersionContent] = {}
    applied = False
    try:
        try:
            revision, repository, read = read_marketplace_archive(
                adapter, config.folder, heartbeat
            )
        except OnyxError as exc:
            if exc.detail == GITHUB_REPOSITORY_NOT_FOUND and authorization is None:
                return _record_failure(
                    marketplace_id,
                    f"GitHub did not find {config.repository}. If it is private, "
                    f"{login_email} must connect GitHub, or another user must "
                    "replace the login.",
                )
            return _record_failure(marketplace_id, exc.detail)
        if not isinstance(read, CompleteMarketplace):
            return _record_failure(marketplace_id, read.reason)
        kept = (
            {}
            if full or revision != stored_revision
            else {
                result.key: result
                for result in previous
                if result.reason_code != MarketplaceReasonCode.SYNC_LIMIT
                and (
                    result.status != MarketplaceEntryStatus.OK
                    or result.key in plugin_ids
                )
            }
        )
        pending = [entry for entry in read.entries if entry.entry_key not in kept]

        def load_current(names: Sequence[str]) -> dict[str, CurrentSyncedPlugin]:
            stored = [name for name in names if name in plugin_ids]
            if not stored:
                return {}
            with get_session_with_current_tenant() as db_session:
                return get_synced_plugins(marketplace_id, stored, db_session)

        built_entries = build_entries(
            pending,
            repository,
            adapter,
            SYNC_BUDGET,
            load_current,
            heartbeat,
            started=started,
        )
        # The generator holds the marketplace files only for the local entries.
        del repository
        file_store = get_default_file_store()
        resolved: dict[
            str,
            ReadyEntry | BlockedPlugin | UnsupportedPlugin | MarketplaceEntryResult,
        ] = {}
        for built in built_entries:
            key = built.entry_key
            if isinstance(built, ReadyEntry):
                # Unchanged, so the apply needs only its result, not its files.
                resolved[key] = entry_result(built)
                continue
            if isinstance(built, LocalPlugin | RemotePlugin):
                resolved[key] = BlockedPlugin(
                    entry_key=key,
                    path=None,
                    reason=SYNC_LIMIT_REASON,
                    reason_code=MarketplaceReasonCode.SYNC_LIMIT,
                )
                continue
            if not isinstance(built, ReadyPlugin):
                resolved[key] = built
                continue
            bundle = built.bundle
            staged[key] = store_version_content(
                bundle.content,
                display_name=f"{bundle.manifest.name}.zip",
                skills=[skill.content for skill in bundle.skills],
                file_store=file_store,
                manifest=bundle.manifest,
                needs=bundle.needs,
                hooks=bundle.hooks,
            )
            resolved[key] = ReadyEntry(
                entry_key=key,
                path=built.path,
                file_manifest=built.file_manifest,
                skill_paths=built.skill_paths,
            )
            # Freed before the generator builds the next bundle.
            del built, bundle
        deferred = sum(
            isinstance(entry, BlockedPlugin)
            and entry.reason_code == MarketplaceReasonCode.SYNC_LIMIT
            for entry in resolved.values()
        )
        try:
            with get_session_with_current_tenant() as db_session:
                login = fetch_user_by_id(db_session, login_user_id)
                result = apply_marketplace_sync__no_commit(
                    marketplace_id=marketplace_id,
                    name=read.name,
                    revision=revision,
                    entries=[
                        kept[entry.entry_key]
                        if entry.entry_key in kept
                        else resolved[entry.entry_key]
                        for entry in read.entries
                    ],
                    staged=staged,
                    created_by=login,
                    db_session=db_session,
                )
                # The lease may have ended during the read or the apply; a
                # newer sync may own the marketplace.
                heartbeat()
                db_session.commit()
                applied = True
        except OnyxError as exc:
            if exc.error_code not in (
                OnyxErrorCode.CONFLICT,
                OnyxErrorCode.INSUFFICIENT_PERMISSIONS,
            ):
                raise
            return _record_failure(marketplace_id, exc.detail)
    except CacheLockLostError:
        logger.warning("Marketplace sync %s lost its lock", marketplace_id)
        return MarketplaceSyncResult(status=MarketplaceSyncStatus.FAILED)
    finally:
        if not applied:
            delete_files_best_effort(
                [content.bundle_file_id for content in staged.values()],
                _BUNDLE_CLEANUP,
            )
    delete_files_best_effort(result.cleanup_file_ids, _BUNDLE_CLEANUP)
    # Only built or fetched entries count as read; a run that read none would
    # repeat itself.
    to_read = sum(isinstance(entry, LocalPlugin | RemotePlugin) for entry in pending)
    return result.model_copy(
        update={
            "more_to_store": 0 < deferred < to_read,
            "retry": any(
                isinstance(entry, BlockedPlugin) and entry.retry
                for entry in resolved.values()
            ),
        }
    )


def _lock_name(marketplace_id: UUID) -> str:
    return f"marketplace_sync:{marketplace_id}"


def _queued_key(marketplace_id: UUID) -> str:
    return f"marketplace_sync_queued:{marketplace_id}"


def _running_key(marketplace_id: UUID) -> str:
    return f"marketplace_syncing:{marketplace_id}"


def _pushed_at(marketplace_id: UUID) -> datetime | None:
    with get_session_with_current_tenant() as db_session:
        return get_marketplace_pushed_at(marketplace_id, db_session)


def _lock_heartbeat(
    marketplace_id: UUID, lock: CacheLock | None, started: float
) -> Heartbeat:
    """Renews the lock and the running key. Raises CacheLockLostError when the
    lock is gone, and an OnyxError with SYNC_TIMEOUT_ERROR when the sync ran
    too long since ``started``."""
    if lock is None:
        return no_heartbeat
    cache = get_cache_backend()

    def heartbeat() -> None:
        if not lock.owned():
            raise CacheLockLostError(f"Marketplace sync {marketplace_id} stopped.")
        if monotonic() - started > SYNC_MAX_SECONDS:
            raise OnyxError(OnyxErrorCode.GATEWAY_TIMEOUT, SYNC_TIMEOUT_ERROR)
        lock.extend(SYNC_LOCK_TIMEOUT_SECONDS)
        cache.set(_running_key(marketplace_id), b"1", ex=SYNC_LOCK_TIMEOUT_SECONDS)

    return heartbeat


def marketplace_syncing(marketplace_id: UUID) -> bool:
    """Queued or running. The running key lives as long as the lock lease, so
    a dead worker cannot leave a marketplace syncing for long."""
    return bool(
        get_cache_backend().exists_many(
            [_queued_key(marketplace_id), _running_key(marketplace_id)]
        )
    )


def _sync_once(
    marketplace_id: UUID, lock: CacheLock, full: bool, pushed_at: datetime | None
) -> bool:
    """Runs one sync. True when it deferred entries after it read some, so
    the next sync reads on. A sync that applied everything settles the push
    that came before it. One that GitHub did not answer for some entries does
    not, so the timed check syncs again. Only a ``full`` run knows that; the
    others keep earlier results unread."""
    try:
        result = sync_marketplace(marketplace_id, lock, full=full)
        if (
            pushed_at is not None
            and full
            and result.status == MarketplaceSyncStatus.APPLIED
            and not result.more_to_store
            and not result.retry
        ):
            with get_session_with_current_tenant() as db_session:
                clear_marketplace_push__no_commit(marketplace_id, pushed_at, db_session)
                db_session.commit()
        return result.more_to_store
    except OnyxError as exc:
        if exc.error_code != OnyxErrorCode.NOT_FOUND:
            _record_failure(marketplace_id, exc.detail)
            raise
        return False
    except Exception:
        _record_failure(marketplace_id, SYNC_FAILED_ERROR)
        raise


def run_marketplace_sync(marketplace_id: UUID, full: bool) -> None:
    """Runs syncs until one defers no entry or reads none, then once more if a
    push came during the run. Only the first run and that push run are
    ``full``; the other runs keep the results that the earlier runs stored.
    Each further run is queued before this one releases the lock, so
    the marketplace reads as syncing throughout. Onyx Lite has no worker to
    queue to, so the API server's background task runs the next one itself.
    A push whose sync fails or dies stays on the marketplace row, and the
    timed check syncs it again."""
    cache = get_cache_backend()
    while True:
        lock = cache.lock(_lock_name(marketplace_id), timeout=SYNC_LOCK_TIMEOUT_SECONDS)
        if not lock.acquire(blocking=False):
            return
        more = False
        try:
            # Running before queued is cleared, so a request in between sees one.
            cache.set(_running_key(marketplace_id), b"1", ex=SYNC_LOCK_TIMEOUT_SECONDS)
            cache.delete(_queued_key(marketplace_id))
            pushed_at = _pushed_at(marketplace_id)
            more = _sync_once(marketplace_id, lock, full, pushed_at)
        finally:
            # Only the lock owner queues the next run and clears the flag; a
            # newer run may own the marketplace now.
            owned = lock.owned()
            if owned:
                if more:
                    cache.set(
                        _queued_key(marketplace_id),
                        b"1",
                        ex=SYNC_QUEUED_SECONDS,
                    )
                cache.delete(_running_key(marketplace_id))
                lock.release()
        # Read after the lock is released. The own task of a push before this
        # read may have found the lock held and quit, so this run queues a
        # full run. A push after it starts one itself.
        rerun = owned and _pushed_at(marketplace_id) not in (None, pushed_at)
        if rerun and not more:
            cache.set(_queued_key(marketplace_id), b"1", ex=SYNC_QUEUED_SECONDS)
        if not (owned and (more or rerun)):
            return
        full = rerun
        if not DISABLE_VECTOR_DB:
            # Sent after the release, so the next run can take the lock.
            try:
                _send_sync_task(marketplace_id, get_current_tenant_id(), full=full)
            except Exception:
                _record_failure(marketplace_id, SYNC_CONTINUE_FAILED_ERROR)
                raise
            return


def request_marketplace_sync(
    marketplace_id: UUID, background_tasks: BackgroundTasks
) -> None:
    """A request while a sync is queued or running does nothing. Otherwise a
    full sync reads every entry, because a remote that tracks a branch can
    change at the same marketplace commit."""
    if marketplace_syncing(marketplace_id):
        return
    enqueue_marketplace_sync(marketplace_id, background_tasks)


def _run_in_tenant(marketplace_id: UUID, tenant_id: str) -> None:
    token = CURRENT_TENANT_ID_CONTEXTVAR.set(tenant_id)
    try:
        run_marketplace_sync(marketplace_id, full=True)
    except Exception:
        logger.exception("Marketplace sync failed: %s", marketplace_id)
    finally:
        CURRENT_TENANT_ID_CONTEXTVAR.reset(token)


def enqueue_marketplace_sync(
    marketplace_id: UUID, background_tasks: BackgroundTasks
) -> None:
    """Onyx Lite runs no Celery workers, so the API server runs the sync."""
    get_cache_backend().set(_queued_key(marketplace_id), b"1", ex=SYNC_QUEUED_SECONDS)
    tenant_id = get_current_tenant_id()
    if DISABLE_VECTOR_DB:
        background_tasks.add_task(_run_in_tenant, marketplace_id, tenant_id)
        return
    _send_sync_task(marketplace_id, tenant_id, full=True)


def enqueue_due_marketplace_syncs(tenant_id: str) -> int:
    """Queue a sync of each GitHub marketplace that has not synced for
    ``MARKETPLACE_RESYNC_INTERVAL`` and is not syncing. Returns the count.
    Each sync is ``full``, because a remote that tracks a branch can change at
    the same marketplace commit. Runs on a Celery worker, so Onyx Lite does
    not resync on its own."""
    if MARKETPLACE_RESYNC_INTERVAL is None:
        return 0
    now = datetime.now(timezone.utc)
    max_age = now - datetime.min.replace(tzinfo=timezone.utc)
    with get_session_with_current_tenant() as db_session:
        due = list_marketplaces_due_for_sync(
            now - min(MARKETPLACE_RESYNC_INTERVAL, max_age), db_session
        )
    queued = 0
    for marketplace_id in due:
        if marketplace_syncing(marketplace_id):
            continue
        get_cache_backend().set(
            _queued_key(marketplace_id), b"1", ex=SYNC_QUEUED_SECONDS
        )
        try:
            _send_sync_task(marketplace_id, tenant_id, full=True)
        except Exception:
            logger.exception(
                "Could not queue the sync of marketplace %s", marketplace_id
            )
            continue
        queued += 1
    return queued


def _send_sync_task(marketplace_id: UUID, tenant_id: str, *, full: bool) -> None:
    """Sends the queued sync to a worker. A failed send clears the queued key,
    so the marketplace does not read as syncing."""
    from onyx.background.celery.versioned_apps.client import app as celery_app

    try:
        celery_app.send_task(
            OnyxCeleryTask.SYNC_MARKETPLACE,
            kwargs={
                "marketplace_id": str(marketplace_id),
                "tenant_id": tenant_id,
                "full": full,
            },
            queue=OnyxCeleryQueues.SANDBOX,
            priority=OnyxCeleryPriority.MEDIUM,
            expires=SYNC_TASK_EXPIRES_SECONDS,
        )
    except Exception:
        get_cache_backend().delete(_queued_key(marketplace_id))
        raise
