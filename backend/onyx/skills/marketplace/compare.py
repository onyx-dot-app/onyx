from collections.abc import Mapping, Sequence
from uuid import UUID

from onyx.skills.marketplace.models import (
    BlockedPlugin,
    CurrentSyncedPlugin,
    MarketplaceEntryResult,
    MarketplaceEntryStatus,
    ReadyEntry,
    ReadyPlugin,
    SyncPlan,
    UnsupportedPlugin,
)


def entry_result(
    entry: ReadyEntry | BlockedPlugin | UnsupportedPlugin | MarketplaceEntryResult,
) -> MarketplaceEntryResult:
    if isinstance(entry, MarketplaceEntryResult):
        return entry
    if isinstance(entry, ReadyEntry):
        return MarketplaceEntryResult(
            key=entry.entry_key, path=entry.path, status=MarketplaceEntryStatus.OK
        )
    if isinstance(entry, BlockedPlugin):
        return MarketplaceEntryResult(
            key=entry.entry_key,
            path=entry.path,
            status=MarketplaceEntryStatus.BLOCKED,
            reason=entry.reason,
            reason_code=entry.reason_code,
            retry=entry.retry,
        )
    return MarketplaceEntryResult(
        key=entry.entry_key,
        path=None,
        status=MarketplaceEntryStatus.NOT_SUPPORTED,
        reason=entry.reason,
        reason_code=entry.reason_code,
        unused_parts=entry.unused_parts,
    )


def needs_version(
    entry: ReadyEntry | ReadyPlugin, plugin: CurrentSyncedPlugin | None
) -> bool:
    """Whether a ready entry needs a stored bundle: it has no plugin yet, or
    its files or skill folders changed. The skill folders count too, because
    Onyx can read other skills from the same files."""
    return (
        plugin is None
        or plugin.file_manifest != entry.file_manifest
        or sorted(plugin.skill_paths) != sorted(entry.skill_paths)
    )


def plan_marketplace_sync(
    entries: Sequence[
        ReadyEntry | BlockedPlugin | UnsupportedPlugin | MarketplaceEntryResult
    ],
    plugin_ids: Mapping[str, UUID],
    current: Mapping[str, CurrentSyncedPlugin],
) -> SyncPlan:
    """``plugin_ids`` holds every synced plugin by name, and ``current`` the
    plugins of the ready entries. A blocked or not supported entry keeps its
    plugin; only an entry that left the repository deletes one. A stored
    result is an entry the sync did not read again: it keeps its result and
    its plugin. A ready one whose plugin is gone needs a bundle that the sync
    did not store."""
    results = [entry_result(entry) for entry in entries]
    present = {result.key for result in results}
    create: list[str] = []
    add_version: dict[str, UUID] = {}
    for entry in entries:
        if isinstance(entry, MarketplaceEntryResult):
            if (
                entry.status == MarketplaceEntryStatus.OK
                and entry.key not in plugin_ids
            ):
                create.append(entry.key)
            continue
        if not isinstance(entry, ReadyEntry):
            continue
        plugin_id = plugin_ids.get(entry.entry_key)
        if plugin_id is None:
            create.append(entry.entry_key)
        elif needs_version(entry, current.get(entry.entry_key)):
            add_version[entry.entry_key] = plugin_id
    return SyncPlan(
        create=create,
        add_version=add_version,
        delete_plugin_ids=sorted(
            plugin_id for name, plugin_id in plugin_ids.items() if name not in present
        ),
        results=results,
    )
