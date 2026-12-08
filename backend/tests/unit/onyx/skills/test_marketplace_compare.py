from collections.abc import Sequence
from uuid import UUID, uuid4

from onyx.skills.marketplace.compare import (
    entry_result,
    needs_version,
    plan_marketplace_sync,
)
from onyx.skills.marketplace.models import (
    BlockedPlugin,
    CurrentSyncedPlugin,
    MarketplaceEntryResult,
    MarketplaceEntryStatus,
    MarketplaceReasonCode,
    ReadyEntry,
    SyncPlan,
    UnsupportedPlugin,
)
from onyx.skills.models import PluginFileEntry


def _manifest(content: str) -> list[PluginFileEntry]:
    return [PluginFileEntry(path="skills/a/SKILL.md", size=1, sha256=content)]


def _ready(
    key: str,
    content: str = "v1",
    *,
    path: str | None = None,
    skill_paths: list[str] | None = None,
) -> ReadyEntry:
    return ReadyEntry(
        entry_key=key,
        path=path or key,
        file_manifest=_manifest(content),
        skill_paths=skill_paths or [],
    )


def _current(
    name: str, content: str = "v1", skill_paths: list[str] | None = None
) -> CurrentSyncedPlugin:
    return CurrentSyncedPlugin(
        plugin_id=uuid4(),
        name=name,
        file_manifest=_manifest(content),
        skill_paths=skill_paths or [],
    )


def _plan(
    entries: Sequence[
        ReadyEntry | BlockedPlugin | UnsupportedPlugin | MarketplaceEntryResult
    ],
    current: Sequence[CurrentSyncedPlugin],
) -> SyncPlan:
    return plan_marketplace_sync(
        entries,
        {plugin.name: plugin.plugin_id for plugin in current},
        {plugin.name: plugin for plugin in current},
    )


def test_new_changed_unchanged_and_moved() -> None:
    same = _current("same")
    changed = _current("changed")
    moved = _current("moved")
    plan = _plan(
        [
            _ready("same"),
            _ready("changed", "v2"),
            _ready("moved", path="elsewhere/moved"),
            _ready("new"),
        ],
        [same, changed, moved],
    )
    assert plan.create == ["new"]
    assert plan.add_version == {"changed": changed.plugin_id}
    assert plan.delete_plugin_ids == []
    moved_result = next(result for result in plan.results if result.key == "moved")
    assert moved_result.path == "elsewhere/moved"


def test_rename_deletes_the_old_plugin_and_adds_a_new_one() -> None:
    old = _current("old-name")
    plan = _plan([_ready("new-name")], [old])
    assert plan.delete_plugin_ids == [old.plugin_id]
    assert plan.create == ["new-name"]


def test_entry_comes_back_as_a_new_plugin() -> None:
    plan = _plan([_ready("back")], [])
    assert plan.create == ["back"]


def test_blocked_and_unsupported_keep_their_plugins() -> None:
    blocked = _current("blocked")
    unsupported = _current("unsupported")
    plan = _plan(
        [
            BlockedPlugin(entry_key="blocked", path="blocked", reason="bad"),
            UnsupportedPlugin(entry_key="unsupported", reason="no"),
            BlockedPlugin(entry_key="new-blocked", path=None, reason="bad"),
        ],
        [blocked, unsupported],
    )
    assert plan.create == []
    assert plan.add_version == {}
    assert plan.delete_plugin_ids == []
    assert [result.status for result in plan.results] == [
        MarketplaceEntryStatus.BLOCKED,
        MarketplaceEntryStatus.NOT_SUPPORTED,
        MarketplaceEntryStatus.BLOCKED,
    ]


def test_every_removed_entry_deletes_its_plugin() -> None:
    current = [_current(f"plugin-{index}") for index in range(10)]
    plan = _plan([_ready("plugin-0")], current)
    assert plan.delete_plugin_ids == sorted(plugin.plugin_id for plugin in current[1:])


def test_a_version_with_no_file_list_gets_a_new_version() -> None:
    plugin_id = UUID(int=1)
    current = CurrentSyncedPlugin(
        plugin_id=plugin_id, name="tool", file_manifest=None, skill_paths=[]
    )
    assert _plan([_ready("tool")], [current]).add_version == {"tool": plugin_id}


def test_equal_files_with_other_skills_get_a_new_version() -> None:
    current = _current("tool", skill_paths=["skills/a", "teams/eng/tdd"])
    assert _plan([_ready("tool")], [current]).add_version == {"tool": current.plugin_id}


def test_needs_version() -> None:
    current = _current("tool", skill_paths=["skills/b", "skills/a"])
    assert needs_version(_ready("tool"), None)
    assert needs_version(
        _ready("tool", "v2", skill_paths=["skills/a", "skills/b"]), current
    )
    assert needs_version(_ready("tool", skill_paths=["skills/a"]), current)
    assert not needs_version(
        _ready("tool", skill_paths=["skills/a", "skills/b"]), current
    )


def test_a_stored_result_keeps_its_result_and_its_plugin() -> None:
    plugin = _current("ready")
    kept = [
        entry_result(_ready("ready")),
        entry_result(
            BlockedPlugin(entry_key="blocked", path="plugins/blocked", reason="bad")
        ),
        entry_result(
            UnsupportedPlugin(
                entry_key="npm",
                reason="npm is not read",
                reason_code=MarketplaceReasonCode.SKILLS_AND_MCP_ONLY,
            )
        ),
    ]
    plan = _plan(kept, [plugin])
    assert (plan.create, plan.add_version, plan.delete_plugin_ids) == ([], {}, [])
    assert plan.results == kept

    # A ready entry whose plugin is gone needs a bundle the sync did not store.
    assert _plan(kept, []).create == ["ready"]
