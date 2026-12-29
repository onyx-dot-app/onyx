"""Utility functions for release notes parsing and caching."""

import contextvars
import re
import threading
from datetime import datetime, timezone

from onyx import __version__
from onyx.cache.factory import get_shared_cache_backend
from onyx.configs.app_configs import INSTANCE_TYPE
from onyx.configs.constants import OnyxRedisLocks
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.release_notes import create_release_notifications_for_versions
from onyx.server.features.release_notes.constants import (
    AUTO_REFRESH_THRESHOLD_SECONDS,
    GITHUB_CHANGELOG_RAW_URL,
    REDIS_CACHE_TTL,
    REDIS_KEY_ETAG,
    REDIS_KEY_FETCHED_AT,
)
from onyx.server.features.release_notes.models import ReleaseNoteEntry
from onyx.utils.background_refresh import fetch_within_deadline
from onyx.utils.datetime import datetime_to_utc
from onyx.utils.logger import setup_logger
from shared_configs.configs import ONYX_AIRGAPPED

logger = setup_logger()

# One refresh thread for each process.
_refresh_running = threading.Lock()


def is_valid_version(version: str) -> bool:
    """Check if version matches vX.Y.Z or vX.Y.Z-suffix.N pattern exactly."""
    return bool(re.match(r"^v\d+\.\d+\.\d+(-[a-zA-Z]+\.\d+)?$", version))


def parse_version_tuple(version: str) -> tuple[int, int, int]:
    """Parse version string to tuple for semantic sorting."""
    clean = re.sub(r"^v", "", version)
    clean = re.sub(r"-.*$", "", clean)
    parts = clean.split(".")
    return (
        int(parts[0]) if len(parts) > 0 else 0,
        int(parts[1]) if len(parts) > 1 else 0,
        int(parts[2]) if len(parts) > 2 else 0,
    )


def is_version_gte(v1: str, v2: str) -> bool:
    """Check if v1 >= v2. Strips suffixes like -cloud.X or -beta.X."""
    return parse_version_tuple(v1) >= parse_version_tuple(v2)


def parse_mdx_to_release_note_entries(mdx_content: str) -> list[ReleaseNoteEntry]:
    """Parse MDX content into ReleaseNoteEntry objects."""
    all_entries = []

    update_pattern = (
        r'<Update\s+label="([^"]+)"\s+description="([^"]+)"'
        r"(?:\s+tags=\{([^}]+)\})?[^>]*>"
        r".*?"
        r"</Update>"
    )

    for match in re.finditer(update_pattern, mdx_content, re.DOTALL):
        version = match.group(1)
        date = match.group(2)

        if is_valid_version(version):
            all_entries.append(
                ReleaseNoteEntry(
                    version=version,
                    date=date,
                    title=f"Onyx {version} is available!",
                )
            )

    if not all_entries:
        raise ValueError("Could not parse any release note entries from MDX.")

    if INSTANCE_TYPE == "cloud":
        # Cloud often runs ahead of docs release tags; always notify on latest release.
        return sorted(
            all_entries, key=lambda x: parse_version_tuple(x.version), reverse=True
        )[:1]

    if __version__ and is_valid_version(__version__):
        entries = [
            entry for entry in all_entries if is_version_gte(entry.version, __version__)
        ]
    elif "nightly" in __version__:
        entries = sorted(
            all_entries, key=lambda x: parse_version_tuple(x.version), reverse=True
        )[:1]
    else:
        entries = all_entries

    return entries


# ============================================================================
# Cache Helpers (ETag + timestamp only)
# ============================================================================


def get_cached_etag() -> str | None:
    cache = get_shared_cache_backend()
    try:
        etag = cache.get(REDIS_KEY_ETAG)
        if etag:
            return etag.decode("utf-8")
        return None
    except Exception as e:
        logger.error("Failed to get cached etag: %s", e)
        return None


def get_last_fetch_time() -> datetime | None:
    cache = get_shared_cache_backend()
    try:
        raw = cache.get(REDIS_KEY_FETCHED_AT)
        if not raw:
            return None

        last_fetch = datetime_to_utc(datetime.fromisoformat(raw.decode("utf-8")))

        return last_fetch
    except Exception as e:
        logger.error("Failed to get last fetch time from cache: %s", e)
        return None


def save_fetch_metadata(etag: str | None) -> None:
    cache = get_shared_cache_backend()
    now = datetime.now(timezone.utc)

    try:
        cache.set(REDIS_KEY_FETCHED_AT, now.isoformat(), ex=REDIS_CACHE_TTL)
        if etag:
            cache.set(REDIS_KEY_ETAG, etag, ex=REDIS_CACHE_TTL)
    except Exception as e:
        logger.error("Failed to save fetch metadata to cache: %s", e)


def is_cache_stale() -> bool:
    """Check if we should fetch from GitHub."""
    last_fetch = get_last_fetch_time()
    if last_fetch is None:
        return True
    age = datetime.now(timezone.utc) - last_fetch
    return age.total_seconds() > AUTO_REFRESH_THRESHOLD_SECONDS


def ensure_release_notes_fresh_and_notify() -> None:
    """
    Check for new release notes and create notifications if needed.

    Called from the notification endpoints. The check runs on its own thread
    with its own session, so the request does not wait for GitHub. New
    notifications show on the next read.
    """
    if ONYX_AIRGAPPED or not is_cache_stale():
        return
    if not _refresh_running.acquire(blocking=False):
        return

    try:
        threading.Thread(
            target=contextvars.copy_context().run,
            args=(_run_refresh,),
            name="release-notes-refresh",
            daemon=True,
        ).start()
    except RuntimeError:
        _refresh_running.release()
        raise


def _run_refresh() -> None:
    try:
        _refresh_release_notes()
    except Exception:
        logger.exception("Failed to refresh the release notes")
    finally:
        _refresh_running.release()


def _refresh_release_notes() -> None:
    """
    Uses ETag for efficient GitHub requests. Database handles notification
    deduplication. All users trigger this, so a lock in the shared cache
    prevents concurrent GitHub requests.
    """
    cache = get_shared_cache_backend()
    lock = cache.lock(
        OnyxRedisLocks.RELEASE_NOTES_FETCH_LOCK,
        timeout=90,
    )

    # Non-blocking acquire - if we can't get the lock, another request is handling it
    acquired = lock.acquire(blocking=False)
    if not acquired:
        logger.debug("Another request is already fetching release notes, skipping.")
        return

    try:
        logger.debug("Checking GitHub for release notes updates.")

        headers: dict[str, str] = {}
        etag = get_cached_etag()
        if etag:
            headers["If-None-Match"] = etag

        try:
            response = fetch_within_deadline(GITHUB_CHANGELOG_RAW_URL, headers)

            if response.status_code == 304:
                logger.debug("Release notes unchanged (304).")
                save_fetch_metadata(etag)
                return

            response.raise_for_status()

            entries = parse_mdx_to_release_note_entries(response.text)
            new_etag = response.headers.get("ETag")
            save_fetch_metadata(new_etag)

            # Create notifications, sorted semantically to create them in chronological order
            entries = sorted(entries, key=lambda x: parse_version_tuple(x.version))
            with get_session_with_current_tenant() as db_session:
                create_release_notifications_for_versions(db_session, entries)

        except Exception as e:
            logger.error("Failed to check release notes: %r", e)
            # Update timestamp even on failure to prevent retry storms
            # We don't save etag on failure to allow retry with conditional request
            save_fetch_metadata(None)
    finally:
        if lock.owned():
            lock.release()
