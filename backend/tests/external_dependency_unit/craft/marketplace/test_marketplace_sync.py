import gc
import json
import threading
import zipfile
from collections.abc import Callable, Collection, Iterator, Mapping
from contextlib import contextmanager
from time import monotonic
from typing import Any
from unittest.mock import patch
from uuid import UUID, uuid4

import pytest
from pydantic import JsonValue
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from onyx.cache.factory import get_cache_backend
from onyx.db import marketplace as db_marketplace
from onyx.db.enums import IntegrationAuthMethod, IntegrationAuthMode
from onyx.db.marketplace import MARKETPLACE_CHANGED_DURING_SYNC, CurrentSyncedPlugin
from onyx.db.models import PluginSkill, PluginVersion, User, UserIntegrationPreference
from onyx.db.plugin import lock_plugin
from onyx.db.skill import delete_skill, list_chat_skills, skill_user_states
from onyx.error_handling.exceptions import OnyxError
from onyx.file_store.file_store import get_default_file_store
from onyx.integrations.connection_models import ConnectionSecret
from onyx.skills.ingest import delete_bundle_blob
from onyx.skills.ingest_from_github import RepositoryArchive
from onyx.skills.limits import SKILL_WRITE_MAX_FILES
from onyx.skills.marketplace import reader, sync
from onyx.skills.marketplace.models import (
    BlockedPlugin,
    CompleteMarketplace,
    GitHubMarketplaceConfig,
    GitHubRepoSource,
    MarketplaceSyncResult,
    MarketplaceSyncStatus,
    ReadyPlugin,
    UnsupportedPlugin,
)
from onyx.skills.marketplace.provider import GitHubMarketplaceAdapter
from onyx.skills.models import PluginVersionContent
from onyx.utils import github
from tests.external_dependency_unit.craft.fake_github import (
    API,
    ARCHIVE,
    GOOD_TOKEN,
    FakeGitHub,
)
from tests.external_dependency_unit.craft.marketplace.helpers import (
    OWNER,
    REPO,
    Connections,
    catalog_with,
    existing_files,
    make_marketplace,
    plugin_files,
    reload,
    synced_plugins,
)
from tests.external_dependency_unit.integration_helpers import (
    delete_integrations,
    give_access,
    make_mcp_integration,
)
from tests.external_dependency_unit.integrations.conftest import add_connection
from tests.unit.onyx.skills.marketplace_fixtures import CLAUDE, skill_md

_MCP_URL = "https://mcp.marketplace-sync.test/mcp"
_UPSTREAM = "upstream"


def _versions(db_session: Session, plugin_id: Any) -> list[int]:
    return list(
        db_session.scalars(
            select(PluginVersion.version_number)
            .where(PluginVersion.plugin_id == plugin_id)
            .order_by(PluginVersion.version_number)
        )
    )


def test_personal_sync_creates_versions_and_deletes(
    db_session: Session,
    users: tuple[User, User, User],
    fake_github: FakeGitHub,
    connections: Connections,  # noqa: ARG001
    marketplace_ids: list[Any],
) -> None:
    owner = users[0]
    fake_github.push(OWNER, REPO, plugin_files("alpha", "beta"))
    marketplace = make_marketplace(
        db_session, marketplace_ids, login=owner, owner=owner
    )

    result = sync.sync_marketplace(marketplace.id, full=True)
    assert result.status == MarketplaceSyncStatus.APPLIED
    plugins = synced_plugins(db_session, marketplace.id)
    assert set(plugins) == {"alpha", "beta"}
    assert all(plugin.author_user_id == owner.id for plugin in plugins.values())
    assert all(plugin.published_version_id is None for plugin in plugins.values())
    ids = {key: plugin.id for key, plugin in plugins.items()}
    stored = reload(db_session, marketplace)
    assert stored.name == "acme-tools"
    assert stored.last_error is None
    assert stored.last_synced_revision is not None
    assert [item["status"] for item in stored.last_sync_result or []] == ["ok", "ok"]
    owner_row = db_session.get(User, owner.id)
    assert owner_row is not None
    # New plugins start off; the owner turns them on one at a time.
    assert not {
        skill.plugin_id
        for skill in list_chat_skills(db_session, owner_row, with_sandbox=False)
    } & set(ids.values())

    files = plugin_files("alpha", "beta")
    files["README.md"] = b"new readme\n"
    fake_github.push(OWNER, REPO, files)
    sync.sync_marketplace(marketplace.id, full=True)
    assert _versions(db_session, ids["alpha"]) == [1]

    fake_github.push(OWNER, REPO, plugin_files("alpha", body="More steps.\n"))
    result = sync.sync_marketplace(marketplace.id, full=True)
    assert result.deleted == [ids["beta"]]
    assert result.versioned == [ids["alpha"]]
    after = synced_plugins(db_session, marketplace.id)
    assert set(after) == {"alpha"}
    assert _versions(db_session, ids["alpha"]) == [1, 2]
    version = db_session.get(PluginVersion, after["alpha"].current_version_id)
    assert version is not None
    assert version.created_by_user_id == owner.id


def test_sync_adds_a_version_when_equal_files_hold_other_skills(
    db_session: Session,
    users: tuple[User, User, User],
    fake_github: FakeGitHub,
    connections: Connections,  # noqa: ARG001
    marketplace_ids: list[Any],
) -> None:
    """A plugin whose current version has other skills than its files hold
    gets a new version on the next sync, even when the files are equal."""
    owner = users[0]
    files = plugin_files("alpha")
    files["plugins/alpha/.claude-plugin/plugin.json"] = json.dumps(
        {"name": "alpha", "skills": ["./extra/tdd"]}
    ).encode()
    files["plugins/alpha/extra/tdd/SKILL.md"] = skill_md("tdd")
    fake_github.push(OWNER, REPO, files)
    marketplace = make_marketplace(
        db_session, marketplace_ids, login=owner, owner=owner
    )
    assert (
        sync.sync_marketplace(marketplace.id, full=True).status
        == MarketplaceSyncStatus.APPLIED
    )
    plugin = synced_plugins(db_session, marketplace.id)["alpha"]
    deleted = db_session.scalars(
        delete(PluginSkill)
        .where(
            PluginSkill.plugin_version_id == plugin.current_version_id,
            PluginSkill.path == "extra/tdd",
        )
        .returning(PluginSkill.path)
    ).all()
    assert deleted == ["extra/tdd"]
    db_session.commit()

    result = sync.sync_marketplace(marketplace.id, full=True)

    assert result.versioned == [plugin.id]
    assert _versions(db_session, plugin.id) == [1, 2]
    current = synced_plugins(db_session, marketplace.id)["alpha"].current_version_id
    assert sorted(
        db_session.scalars(
            select(PluginSkill.path).where(PluginSkill.plugin_version_id == current)
        )
    ) == ["extra/tdd", "skills/alpha"]
    assert sync.sync_marketplace(marketplace.id, full=True).versioned == []


@pytest.mark.parametrize(
    ("file", "content"),
    [
        ("skills/alpha/SKILL.md", b"no frontmatter"),
        # Text that PostgreSQL cannot store blocks only its own entry.
        (
            "skills/alpha/SKILL.md",
            b'---\nname: alpha\ndescription: "a\\ud800"\n---\nText.\n',
        ),
        (
            ".claude-plugin/plugin.json",
            b'{"name": "alpha", "description": "a\\ud800"}',
        ),
    ],
)
def test_blocked_entry_keeps_its_plugin(
    file: str,
    content: bytes,
    db_session: Session,
    users: tuple[User, User, User],
    fake_github: FakeGitHub,
    connections: Connections,  # noqa: ARG001
    marketplace_ids: list[Any],
) -> None:
    owner = users[0]
    fake_github.push(OWNER, REPO, plugin_files("alpha"))
    marketplace = make_marketplace(
        db_session, marketplace_ids, login=owner, owner=owner
    )
    sync.sync_marketplace(marketplace.id, full=True)
    plugin = synced_plugins(db_session, marketplace.id)["alpha"]
    version_id = plugin.current_version_id

    files = plugin_files("alpha")
    files[f"plugins/alpha/{file}"] = content
    fake_github.push(OWNER, REPO, files)
    result = sync.sync_marketplace(marketplace.id, full=True)
    assert result.status == MarketplaceSyncStatus.APPLIED
    assert result.blocked == ["alpha"]
    kept = synced_plugins(db_session, marketplace.id)["alpha"]
    assert kept.current_version_id == version_id
    assert reload(db_session, marketplace).last_sync_result == [
        {
            "key": "alpha",
            "path": "plugins/alpha",
            "status": "blocked",
            "reason": result_reason(reload(db_session, marketplace).last_sync_result),
            "reason_code": None,
            "unused_parts": [],
            "retry": False,
        }
    ]


def test_links_sync_as_their_targets_and_block_only_the_plugin_that_keeps_them(
    db_session: Session,
    users: tuple[User, User, User],
    fake_github: FakeGitHub,
    connections: Connections,  # noqa: ARG001
    marketplace_ids: list[Any],
) -> None:
    owner = users[0]
    files = plugin_files("alpha", "beta", "gamma")
    files["shared/CLAUDE.md"] = b"Shared rules.\n"
    files["shared/skills/helper/SKILL.md"] = skill_md("helper")
    fake_github.push(
        OWNER,
        REPO,
        files,
        links={
            "plugins/alpha/CLAUDE.md": "../../shared/CLAUDE.md",
            "plugins/alpha/skills/helper": "../../../shared/skills/helper",
            "plugins/beta/escape.md": "../../../outside.md",
            "docs/plugins": "../plugins",
            "docs/escape.md": "../../outside.md",
        },
    )
    marketplace = make_marketplace(
        db_session, marketplace_ids, login=owner, owner=owner
    )

    result = sync.sync_marketplace(marketplace.id, full=True)

    assert result.status == MarketplaceSyncStatus.APPLIED
    assert result.blocked == ["beta"]
    plugins = synced_plugins(db_session, marketplace.id)
    assert set(plugins) == {"alpha", "gamma"}
    version = db_session.get(PluginVersion, plugins["alpha"].current_version_id)
    assert version is not None and version.bundle_file_id is not None
    with zipfile.ZipFile(
        get_default_file_store().read_file(version.bundle_file_id)
    ) as bundle:
        assert bundle.read("CLAUDE.md") == b"Shared rules.\n"
        assert bundle.read("skills/helper/SKILL.md") == skill_md("helper")
    assert set(
        db_session.scalars(
            select(PluginSkill.path).where(PluginSkill.plugin_version_id == version.id)
        )
    ) == {"skills/alpha", "skills/helper"}
    beta = next(
        item
        for item in reload(db_session, marketplace).last_sync_result or []
        if item["key"] == "beta"
    )
    assert beta["reason"] == (
        "The symbolic link at 'plugins/beta/escape.md' points outside the "
        "repository. Replace it with a regular file."
    )


def test_paths_that_are_not_utf8_block_only_their_plugins(
    db_session: Session,
    users: tuple[User, User, User],
    fake_github: FakeGitHub,
    connections: Connections,  # noqa: ARG001
    marketplace_ids: list[Any],
) -> None:
    owner = users[0]
    files = plugin_files("alpha", "beta", "gamma")
    # tarfile decodes each byte that is not UTF-8 as a surrogate: 0xff as U+DCFF.
    files["plugins/beta/skills/beta/\udcff.md"] = b"notes"
    fake_github.push(
        OWNER,
        REPO,
        files,
        links={"plugins/gamma/skills/gamma/notes.md": "\udcfe.md"},
    )
    marketplace = make_marketplace(
        db_session, marketplace_ids, login=owner, owner=owner
    )

    result = sync.sync_marketplace(marketplace.id, full=True)

    assert result.status == MarketplaceSyncStatus.APPLIED
    assert result.blocked == ["beta", "gamma"]
    assert set(synced_plugins(db_session, marketplace.id)) == {"alpha"}
    stored = reload(db_session, marketplace)
    assert stored.last_error is None
    assert [
        (item["key"], item["reason"]) for item in stored.last_sync_result or []
    ] == [
        ("alpha", None),
        (
            "beta",
            "The name of 'plugins/beta/skills/beta/\\xff.md' is not UTF-8 text. "
            "Rename it.",
        ),
        (
            "gamma",
            "The symbolic link at 'plugins/gamma/skills/gamma/notes.md' points to "
            "'\\xfe.md', which is not UTF-8 text. Replace it with a regular file.",
        ),
    ]


def result_reason(results: list[dict[str, Any]] | None) -> str:
    assert results
    reason = results[0]["reason"]
    assert isinstance(reason, str) and reason
    return reason


def test_failed_read_changes_nothing(
    db_session: Session,
    users: tuple[User, User, User],
    fake_github: FakeGitHub,
    connections: Connections,  # noqa: ARG001
    marketplace_ids: list[Any],
) -> None:
    owner = users[0]
    fake_github.push(OWNER, REPO, plugin_files("alpha"))
    marketplace = make_marketplace(
        db_session, marketplace_ids, login=owner, owner=owner
    )
    sync.sync_marketplace(marketplace.id, full=True)
    revision = reload(db_session, marketplace).last_synced_revision

    fake_github.push(OWNER, REPO, {CLAUDE: b"{broken"})
    result = sync.sync_marketplace(marketplace.id, full=True)
    assert result.status == MarketplaceSyncStatus.FAILED
    stored = reload(db_session, marketplace)
    assert stored.last_error is not None and "not valid JSON" in stored.last_error
    assert stored.last_synced_revision == revision
    assert set(synced_plugins(db_session, marketplace.id)) == {"alpha"}


def test_sync_deletes_every_removed_entry(
    db_session: Session,
    users: tuple[User, User, User],
    fake_github: FakeGitHub,
    connections: Connections,  # noqa: ARG001
    marketplace_ids: list[Any],
) -> None:
    owner = users[0]
    fake_github.push(
        OWNER, REPO, plugin_files(*[f"tool-{index}" for index in range(8)])
    )
    marketplace = make_marketplace(
        db_session, marketplace_ids, login=owner, owner=owner
    )
    sync.sync_marketplace(marketplace.id, full=True)

    fake_github.push(OWNER, REPO, plugin_files("tool-0", "new-tool"))
    result = sync.sync_marketplace(marketplace.id, full=True)
    assert result.status == MarketplaceSyncStatus.APPLIED
    assert len(result.deleted) == 7
    assert set(synced_plugins(db_session, marketplace.id)) == {"tool-0", "new-tool"}


def test_the_entry_name_names_the_plugin(
    db_session: Session,
    users: tuple[User, User, User],
    fake_github: FakeGitHub,
    connections: Connections,  # noqa: ARG001
    marketplace_ids: list[Any],
) -> None:
    owner = users[0]
    files = plugin_files("alpha")
    files["plugins/alpha/.claude-plugin/plugin.json"] = json.dumps(
        {"name": "other-name"}
    ).encode()
    fake_github.push(OWNER, REPO, files)
    marketplace = make_marketplace(
        db_session, marketplace_ids, login=owner, owner=owner
    )
    sync.sync_marketplace(marketplace.id, full=True)
    plugin_id = synced_plugins(db_session, marketplace.id)["alpha"].id

    files["plugins/alpha/skills/alpha/SKILL.md"] += b"More steps.\n"
    fake_github.push(OWNER, REPO, files)
    result = sync.sync_marketplace(marketplace.id, full=True)
    assert result.versioned == [plugin_id]
    assert set(synced_plugins(db_session, marketplace.id)) == {"alpha"}


def test_failed_upload_leaves_no_rows_and_no_files(
    db_session: Session,
    users: tuple[User, User, User],
    fake_github: FakeGitHub,
    connections: Connections,  # noqa: ARG001
    marketplace_ids: list[Any],
    staged_file_ids: list[str],
) -> None:
    owner = users[0]
    fake_github.push(OWNER, REPO, plugin_files("alpha", "beta"))
    marketplace = make_marketplace(
        db_session, marketplace_ids, login=owner, owner=owner
    )
    real_store = sync.store_version_content
    calls = 0

    def fail_second(*args: Any, **kwargs: Any) -> Any:
        nonlocal calls
        calls += 1
        if calls == 2:
            raise RuntimeError("storage is down")
        return real_store(*args, **kwargs)

    with (
        patch.object(sync, "store_version_content", fail_second),
        pytest.raises(RuntimeError),
    ):
        sync.sync_marketplace(marketplace.id, full=True)
    assert synced_plugins(db_session, marketplace.id) == {}
    assert len(staged_file_ids) == 1
    assert existing_files(db_session, staged_file_ids) == set()

    assert (
        sync.sync_marketplace(marketplace.id, full=True).status
        == MarketplaceSyncStatus.APPLIED
    )
    assert set(synced_plugins(db_session, marketplace.id)) == {"alpha", "beta"}


def test_failed_commit_leaves_no_rows_and_no_files(
    db_session: Session,
    users: tuple[User, User, User],
    fake_github: FakeGitHub,
    connections: Connections,  # noqa: ARG001
    marketplace_ids: list[Any],
    staged_file_ids: list[str],
) -> None:
    owner = users[0]
    fake_github.push(OWNER, REPO, plugin_files("alpha", "beta"))
    marketplace = make_marketplace(
        db_session, marketplace_ids, login=owner, owner=owner
    )
    real_apply = sync.apply_marketplace_sync__no_commit

    def apply_then_fail(**kwargs: Any) -> MarketplaceSyncResult:
        real_apply(**kwargs)
        raise RuntimeError("commit failed")

    with (
        patch.object(sync, "apply_marketplace_sync__no_commit", apply_then_fail),
        pytest.raises(RuntimeError),
    ):
        sync.sync_marketplace(marketplace.id, full=True)
    assert synced_plugins(db_session, marketplace.id) == {}
    assert len(staged_file_ids) == 2
    assert existing_files(db_session, staged_file_ids) == set()
    assert reload(db_session, marketplace).last_synced_revision is None


def test_remote_entries_and_private_repository(
    db_session: Session,
    users: tuple[User, User, User],
    fake_github: FakeGitHub,
    connections: Connections,
    marketplace_ids: list[Any],
) -> None:
    owner = users[0]
    fake_github.push(
        "acme",
        "remote",
        {"skills/remote/SKILL.md": skill_md("remote")},
    )
    fake_github.push(
        OWNER,
        REPO,
        {
            CLAUDE: catalog_with(
                [
                    {
                        "name": "remote",
                        "source": {"source": "github", "repo": "acme/remote"},
                    },
                    {
                        "name": "missing",
                        "source": {"source": "github", "repo": "acme/missing"},
                    },
                ]
            )
        },
        private=True,
    )
    marketplace = make_marketplace(
        db_session, marketplace_ids, login=owner, owner=owner
    )

    assert (
        sync.sync_marketplace(marketplace.id, full=True).status
        == MarketplaceSyncStatus.FAILED
    )
    assert reload(db_session, marketplace).last_error == (
        f"GitHub did not find {OWNER}/{REPO}. If it is private, {owner.email} "
        "must connect GitHub, or another user must replace the login."
    )

    connections.connected.add(owner.id)
    result = sync.sync_marketplace(marketplace.id, full=True)
    assert result.status == MarketplaceSyncStatus.APPLIED
    assert result.blocked == ["missing"]
    assert set(synced_plugins(db_session, marketplace.id)) == {"remote"}
    assert reload(db_session, marketplace).last_error is None


def test_a_private_repository_syncs_with_the_github_connection_of_the_login(
    db_session: Session,
    users: tuple[User, User, User],
    fake_github: FakeGitHub,
    marketplace_ids: list[Any],
) -> None:
    """The sync reads a private repository with the login's connection to a
    GitHub integration from the catalog. A login with no connection gets the error that
    names the connection."""
    owner = users[0]
    fake_github.push(OWNER, REPO, plugin_files("deploy"), private=True)
    marketplace = make_marketplace(
        db_session, marketplace_ids, login=owner, owner=owner
    )
    github_integration, _ = make_mcp_integration(
        db_session,
        server_url="https://api.githubcopilot.com/mcp/",
        auth_mode=IntegrationAuthMode.INDIVIDUAL,
        auth_method=IntegrationAuthMethod.OAUTH2,
    )
    try:
        give_access(db_session, [github_integration], turned_on_for=[owner.id])

        assert (
            sync.sync_marketplace(marketplace.id, full=True).status
            == MarketplaceSyncStatus.FAILED
        )
        assert reload(db_session, marketplace).last_error == (
            f"GitHub did not find {OWNER}/{REPO}. If it is private, {owner.email} "
            "must connect GitHub, or another user must replace the login."
        )

        add_connection(
            db_session,
            github_integration,
            owner.id,
            ConnectionSecret(
                access_token=GOOD_TOKEN.removeprefix("Bearer "), token_type="Bearer"
            ),
        )
        result = sync.sync_marketplace(marketplace.id, full=True)
        assert result.status == MarketplaceSyncStatus.APPLIED
        assert set(synced_plugins(db_session, marketplace.id)) == {"deploy"}
    finally:
        delete_integrations(db_session, [github_integration.id])


def _push_remote_marketplace(
    fake_github: FakeGitHub, repos: list[str], *, pinned: set[str]
) -> None:
    """One remote entry per repository; the ones in ``pinned`` name a commit."""
    shas = {
        repo: fake_github.push(
            _UPSTREAM, repo, {f"skills/{repo}/SKILL.md": skill_md(repo)}
        )
        for repo in repos
    }
    fake_github.push(
        OWNER,
        REPO,
        {
            CLAUDE: catalog_with(
                [
                    {
                        "name": repo,
                        "source": {"source": "github", "repo": f"{_UPSTREAM}/{repo}"}
                        | ({"sha": shas[repo]} if repo in pinned else {}),
                    }
                    for repo in repos
                ]
            )
        },
    )


def test_remote_repositories_are_fetched_in_parallel_in_entry_order(
    db_session: Session,
    users: tuple[User, User, User],
    fake_github: FakeGitHub,
    connections: Connections,  # noqa: ARG001
    marketplace_ids: list[Any],
) -> None:
    owner = users[0]
    repos = ["one", "two", "three", "four"]
    _push_remote_marketplace(fake_github, repos, pinned=set(repos))
    marketplace = make_marketplace(
        db_session, marketplace_ids, login=owner, owner=owner
    )
    # Every remote download waits until all four are in flight at once.
    fake_github.barriers = {f"{ARCHIVE}/{_UPSTREAM}/": threading.Barrier(len(repos))}

    result = sync.sync_marketplace(marketplace.id, full=True)

    assert result.status == MarketplaceSyncStatus.APPLIED
    assert [
        (item["key"], item["status"])
        for item in reload(db_session, marketplace).last_sync_result or []
    ] == [(repo, "ok") for repo in repos]


def test_a_sync_loads_stored_file_lists_per_batch_and_applies_only_the_changed(
    db_session: Session,
    users: tuple[User, User, User],
    fake_github: FakeGitHub,
    connections: Connections,  # noqa: ARG001
    marketplace_ids: list[Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner = users[0]
    repos = [
        f"repo-{index}" for index in range(reader.REMOTE_REPOSITORY_FETCH_WORKERS + 2)
    ]
    _push_remote_marketplace(fake_github, repos, pinned=set())
    marketplace = make_marketplace(
        db_session, marketplace_ids, login=owner, owner=owner
    )
    sync.sync_marketplace(marketplace.id, full=True)
    changed = repos[-1]
    fake_github.push(
        _UPSTREAM, changed, {f"skills/{changed}/SKILL.md": skill_md(changed) + b"!"}
    )
    read_loads: list[list[str]] = []
    apply_loads: list[list[str]] = []
    for module, loads in ((sync, read_loads), (db_marketplace, apply_loads)):
        real_get = module.get_synced_plugins

        def get_synced_plugins(
            marketplace_id: UUID,
            names: Collection[str],
            db_session: Session,
            real_get: Callable[
                [UUID, Collection[str], Session], dict[str, CurrentSyncedPlugin]
            ] = real_get,
            loads: list[list[str]] = loads,
        ) -> dict[str, CurrentSyncedPlugin]:
            loads.append(sorted(names))
            return real_get(marketplace_id, names, db_session)

        monkeypatch.setattr(module, "get_synced_plugins", get_synced_plugins)

    result = sync.sync_marketplace(marketplace.id, full=True)

    assert result.status == MarketplaceSyncStatus.APPLIED
    assert len(result.versioned) == 1
    # Each fetch batch loads the file lists of its own entries only.
    batch = reader.REMOTE_REPOSITORY_FETCH_WORKERS
    assert read_loads == [sorted(repos[:batch]), sorted(repos[batch:])]
    assert apply_loads == [[changed]]


def test_remote_fetch_retries_github_errors(
    db_session: Session,
    users: tuple[User, User, User],
    fake_github: FakeGitHub,
    connections: Connections,  # noqa: ARG001
    marketplace_ids: list[Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner = users[0]
    _push_remote_marketplace(fake_github, ["one", "two"], pinned={"one"})
    marketplace = make_marketplace(
        db_session, marketplace_ids, login=owner, owner=owner
    )
    monkeypatch.setattr(github, "sleep", lambda _seconds: None)
    # No login, so no request has a logged-in fallback and each one retries.
    fake_github.scripted = {
        f"{ARCHIVE}/{_UPSTREAM}/one/": [(503, {}), (502, {})],
        f"{ARCHIVE}/{_UPSTREAM}/two/": [(429, {"Retry-After": "7"})],
    }

    result = sync.sync_marketplace(marketplace.id, full=True)

    assert result.status == MarketplaceSyncStatus.APPLIED
    assert result.blocked == []
    assert set(synced_plugins(db_session, marketplace.id)) == {"one", "two"}


def test_remote_fetches_stay_within_the_worker_count(
    db_session: Session,
    users: tuple[User, User, User],
    fake_github: FakeGitHub,
    connections: Connections,  # noqa: ARG001
    marketplace_ids: list[Any],
) -> None:
    owner = users[0]
    repos = ["one", "two", "three", "four"]
    _push_remote_marketplace(fake_github, repos, pinned=set(repos))
    marketplace = make_marketplace(
        db_session, marketplace_ids, login=owner, owner=owner
    )
    # Downloads go through in pairs, so each batch of two fills up.
    fake_github.barriers = {f"{ARCHIVE}/{_UPSTREAM}/": threading.Barrier(2)}

    with patch.object(reader, "REMOTE_REPOSITORY_FETCH_WORKERS", 2):
        result = sync.sync_marketplace(marketplace.id, full=True)

    assert result.status == MarketplaceSyncStatus.APPLIED
    assert fake_github.max_in_flight == 2


def test_a_slow_batch_renews_the_sync_lock(
    fake_github: FakeGitHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    _push_remote_marketplace(fake_github, ["one"], pinned={"one"})
    monkeypatch.setattr(reader, "HEARTBEAT_SECONDS", 0.01)
    lease_seconds = 1
    cache = get_cache_backend()
    lock = cache.lock(f"test-marketplace-lock-{uuid4()}", timeout=lease_seconds)
    marketplace_id = uuid4()
    assert lock.acquire(blocking=False)
    try:
        renew = sync._lock_heartbeat(marketplace_id, lock, monotonic())
        # The download outlasts the lock's first lease, so only the renewals
        # keep the lock.
        downloaded = threading.Event()
        fake_github.gates = {f"{ARCHIVE}/{_UPSTREAM}/": downloaded}
        calls: list[str] = []
        started = monotonic()

        def heartbeat() -> None:
            renew()
            # Only the calling thread may renew the lock.
            calls.append(threading.current_thread().name)
            if monotonic() - started > lease_seconds * 2:
                downloaded.set()

        adapter = GitHubMarketplaceAdapter(
            GitHubMarketplaceConfig(owner=OWNER, repo=REPO), None
        )
        _, repository, read = reader.read_marketplace_archive(adapter, None, heartbeat)
        assert isinstance(read, CompleteMarketplace)
        built = list(
            reader.build_entries(
                read.entries,
                repository,
                adapter,
                sync.SYNC_BUDGET,
                lambda _names: {},
                heartbeat,
                started=monotonic(),
            )
        )

        assert [type(entry) for entry in built] == [ReadyPlugin]
        assert lock.owned()
        assert set(calls) == {threading.current_thread().name}
    finally:
        cache.delete(sync._running_key(marketplace_id))
        if lock.owned():
            lock.release()


def test_the_marketplace_download_and_each_build_renew_the_sync_lock(
    fake_github: FakeGitHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    _push_remote_marketplace(fake_github, ["one", "two"], pinned={"one", "two"})
    monkeypatch.setattr(reader, "HEARTBEAT_SECONDS", 0.01)
    # The marketplace download finishes only after the lock was renewed.
    downloaded = threading.Event()
    fake_github.gates = {f"{ARCHIVE}/{OWNER}/{REPO}/": downloaded}
    events: list[str] = []
    real_build = reader.build_entry_bundle

    adapter = GitHubMarketplaceAdapter(
        GitHubMarketplaceConfig(owner=OWNER, repo=REPO), None
    )
    real_fetch = adapter.fetch

    def heartbeat() -> None:
        events.append("heartbeat")
        if events.count("heartbeat") >= 2:
            downloaded.set()

    def recording_fetch(revision: str) -> bytes:
        archive = real_fetch(revision)
        events.append("downloaded")
        return archive

    def recording_build(
        repository: RepositoryArchive,
        root: str,
        entry: Mapping[str, JsonValue],
        entry_key: str,
        *,
        listed_skills_only: bool,
    ) -> ReadyPlugin | BlockedPlugin | UnsupportedPlugin:
        events.append("build")
        return real_build(
            repository,
            root,
            entry,
            entry_key,
            listed_skills_only=listed_skills_only,
        )

    with (
        patch.object(reader, "build_entry_bundle", recording_build),
        patch.object(adapter, "fetch", recording_fetch),
    ):
        _, repository, read = reader.read_marketplace_archive(adapter, None, heartbeat)
        assert isinstance(read, CompleteMarketplace)
        built = list(
            reader.build_entries(
                read.entries,
                repository,
                adapter,
                sync.SYNC_BUDGET,
                lambda _names: {},
                heartbeat,
                started=monotonic(),
            )
        )

    assert [type(entry) for entry in built] == [ReadyPlugin, ReadyPlugin]
    assert events[: events.index("downloaded")].count("heartbeat") >= 2
    builds = [index for index, event in enumerate(events) if event == "build"]
    assert len(builds) == 2
    # Each build renews the lock before and after it, the last one too.
    assert all(
        events[index - 1] == events[index + 1] == "heartbeat" for index in builds
    )


def test_every_public_remote_repository_syncs_without_api_calls(
    db_session: Session,
    users: tuple[User, User, User],
    fake_github: FakeGitHub,
    connections: Connections,  # noqa: ARG001
    marketplace_ids: list[Any],
) -> None:
    owner = users[0]
    count = 210
    sources: list[dict[str, Any]] = []
    for index in range(count):
        repo = f"r{index}"
        kind = index % 3
        sha = fake_github.push(
            _UPSTREAM,
            repo,
            {f"skills/{repo}/SKILL.md": skill_md(repo)},
            ref="dev" if kind == 1 else "main",
        )
        source: dict[str, Any] = {"source": "github", "repo": f"{_UPSTREAM}/{repo}"}
        if kind == 0:
            source["sha"] = sha
        elif kind == 1:
            source["ref"] = "dev"
        sources.append({"name": repo, "source": source})
    fake_github.push(OWNER, REPO, {CLAUDE: catalog_with(sources)})
    marketplace = make_marketplace(
        db_session, marketplace_ids, login=owner, owner=owner
    )

    result = sync.sync_marketplace(marketplace.id, full=True)

    assert result.status == MarketplaceSyncStatus.APPLIED
    assert result.blocked == []
    assert len(synced_plugins(db_session, marketplace.id)) == count
    assert [
        url for url in fake_github.urls if url.startswith(f"{API}/repos/{_UPSTREAM}/")
    ] == []


def test_a_remote_branch_with_a_slash_syncs(
    db_session: Session,
    users: tuple[User, User, User],
    fake_github: FakeGitHub,
    connections: Connections,  # noqa: ARG001
    marketplace_ids: list[Any],
) -> None:
    owner = users[0]
    fake_github.push(
        _UPSTREAM,
        "slashed",
        {"skills/slashed/SKILL.md": skill_md("slashed")},
        ref="release/v1",
    )
    fake_github.push(_UPSTREAM, "slashed", {"README.md": b"main"})
    source = {"source": "github", "repo": f"{_UPSTREAM}/slashed", "ref": "release/v1"}
    fake_github.push(
        OWNER, REPO, {CLAUDE: catalog_with([{"name": "slashed", "source": source}])}
    )
    marketplace = make_marketplace(
        db_session, marketplace_ids, login=owner, owner=owner
    )

    result = sync.sync_marketplace(marketplace.id, full=True)

    assert result.status == MarketplaceSyncStatus.APPLIED
    assert result.blocked == []
    assert set(synced_plugins(db_session, marketplace.id)) == {"slashed"}
    assert f"{ARCHIVE}/{_UPSTREAM}/slashed/tar.gz/release%2Fv1" in fake_github.urls


def test_bundles_are_stored_during_the_read(
    db_session: Session,
    users: tuple[User, User, User],
    fake_github: FakeGitHub,
    connections: Connections,  # noqa: ARG001
    marketplace_ids: list[Any],
) -> None:
    owner = users[0]
    _push_remote_marketplace(fake_github, ["one", "two"], pinned={"one", "two"})
    marketplace = make_marketplace(
        db_session, marketplace_ids, login=owner, owner=owner
    )
    urls_at_store: list[list[str]] = []
    real_store = sync.store_version_content

    def recording_store(*args: Any, **kwargs: Any) -> PluginVersionContent:
        urls_at_store.append(list(fake_github.urls))
        return real_store(*args, **kwargs)

    with (
        patch.object(reader, "REMOTE_REPOSITORY_FETCH_WORKERS", 1),
        patch.object(sync, "store_version_content", recording_store),
    ):
        result = sync.sync_marketplace(marketplace.id, full=True)

    assert result.status == MarketplaceSyncStatus.APPLIED
    assert len(urls_at_store) == 2
    # The first bundle was stored before the second repository was fetched.
    assert not any(f"/{_UPSTREAM}/two/" in url for url in urls_at_store[0])


def test_unchanged_entries_store_nothing(
    db_session: Session,
    users: tuple[User, User, User],
    fake_github: FakeGitHub,
    connections: Connections,  # noqa: ARG001
    marketplace_ids: list[Any],
) -> None:
    owner = users[0]
    fake_github.push(OWNER, REPO, plugin_files("alpha", "beta"))
    marketplace = make_marketplace(
        db_session, marketplace_ids, login=owner, owner=owner
    )
    sync.sync_marketplace(marketplace.id, full=True)
    stored: list[str] = []
    real_store = sync.store_version_content

    def recording_store(*args: Any, **kwargs: Any) -> PluginVersionContent:
        stored.append(kwargs["display_name"])
        return real_store(*args, **kwargs)

    with patch.object(sync, "store_version_content", recording_store):
        assert sync.sync_marketplace(marketplace.id, full=True).versioned == []
        assert stored == []

        files = plugin_files("alpha", "beta")
        files["plugins/beta/skills/renamed/SKILL.md"] = files.pop(
            "plugins/beta/skills/beta/SKILL.md"
        )
        fake_github.push(OWNER, REPO, files)
        assert len(sync.sync_marketplace(marketplace.id, full=True).versioned) == 1
    assert stored == ["beta.zip"]


def test_a_batch_downloads_with_no_earlier_archive_in_memory(
    db_session: Session,
    users: tuple[User, User, User],
    fake_github: FakeGitHub,
    connections: Connections,  # noqa: ARG001
    marketplace_ids: list[Any],
) -> None:
    owner = users[0]
    _push_remote_marketplace(fake_github, ["one", "two"], pinned={"one", "two"})
    marketplace = make_marketplace(
        db_session, marketplace_ids, login=owner, owner=owner
    )
    live_at_second_fetch: list[int] = []
    real_fetch = reader._fetch_remote

    def counting_fetch(
        adapter: GitHubMarketplaceAdapter, source: GitHubRepoSource
    ) -> RepositoryArchive | OnyxError:
        if source.repo == "two":
            gc.collect()
            live_at_second_fetch.append(
                sum(isinstance(item, RepositoryArchive) for item in gc.get_objects())
            )
        return real_fetch(adapter, source)

    with (
        patch.object(reader, "REMOTE_REPOSITORY_FETCH_WORKERS", 1),
        patch.object(reader, "_fetch_remote", counting_fetch),
    ):
        assert sync.sync_marketplace(marketplace.id, full=True).blocked == []

    assert live_at_second_fetch == [0]


def test_a_bundle_builds_with_no_earlier_bundle_in_memory(
    db_session: Session,
    users: tuple[User, User, User],
    fake_github: FakeGitHub,
    connections: Connections,  # noqa: ARG001
    marketplace_ids: list[Any],
) -> None:
    owner = users[0]
    fake_github.push(OWNER, REPO, plugin_files("alpha", "beta"))
    marketplace = make_marketplace(
        db_session, marketplace_ids, login=owner, owner=owner
    )
    live_at_second_build: list[int] = []
    real_build = reader.build_entry_bundle

    def counting_build(
        repository: RepositoryArchive,
        root: str,
        entry: Mapping[str, JsonValue],
        entry_key: str,
        *,
        listed_skills_only: bool,
    ) -> ReadyPlugin | BlockedPlugin | UnsupportedPlugin:
        if entry_key == "beta":
            gc.collect()
            live_at_second_build.append(
                sum(isinstance(item, ReadyPlugin) for item in gc.get_objects())
            )
        return real_build(
            repository, root, entry, entry_key, listed_skills_only=listed_skills_only
        )

    with patch.object(reader, "build_entry_bundle", counting_build):
        assert sync.sync_marketplace(marketplace.id, full=True).blocked == []

    assert live_at_second_build == [0]


def test_a_failure_after_the_commit_keeps_the_stored_bundles(
    db_session: Session,
    users: tuple[User, User, User],
    fake_github: FakeGitHub,
    connections: Connections,  # noqa: ARG001
    marketplace_ids: list[Any],
    staged_file_ids: list[str],
) -> None:
    owner = users[0]
    fake_github.push(OWNER, REPO, plugin_files("alpha"))
    marketplace = make_marketplace(
        db_session, marketplace_ids, login=owner, owner=owner
    )
    real_session = sync.get_session_with_current_tenant
    real_apply = sync.apply_marketplace_sync__no_commit
    applied: list[bool] = []

    def apply(**kwargs: Any) -> MarketplaceSyncResult:
        applied.append(True)
        return real_apply(**kwargs)

    @contextmanager
    def session_that_fails_to_close() -> Iterator[Session]:
        with real_session() as session:
            yield session
        if applied and session_closes == []:
            session_closes.append(True)
            raise RuntimeError("the session failed to close")

    session_closes: list[bool] = []
    with (
        patch.object(sync, "apply_marketplace_sync__no_commit", apply),
        patch.object(
            sync, "get_session_with_current_tenant", session_that_fails_to_close
        ),
        pytest.raises(RuntimeError),
    ):
        sync.sync_marketplace(marketplace.id, full=True)

    assert set(synced_plugins(db_session, marketplace.id)) == {"alpha"}
    assert len(staged_file_ids) == 1
    assert existing_files(db_session, staged_file_ids) == set(staged_file_ids)


def test_a_failure_during_the_read_deletes_the_stored_bundles(
    db_session: Session,
    users: tuple[User, User, User],
    fake_github: FakeGitHub,
    connections: Connections,  # noqa: ARG001
    marketplace_ids: list[Any],
    staged_file_ids: list[str],
) -> None:
    owner = users[0]
    _push_remote_marketplace(fake_github, ["one", "two"], pinned={"one", "two"})
    marketplace = make_marketplace(
        db_session, marketplace_ids, login=owner, owner=owner
    )
    real_fetch = reader._fetch_remote

    def fail_second_repository(*args: Any) -> Any:
        if args[1].repo == "two":
            raise RuntimeError("worker crashed")
        return real_fetch(*args)

    with (
        patch.object(reader, "REMOTE_REPOSITORY_FETCH_WORKERS", 1),
        patch.object(reader, "_fetch_remote", fail_second_repository),
        pytest.raises(RuntimeError),
    ):
        sync.sync_marketplace(marketplace.id, full=True)

    assert len(staged_file_ids) == 1
    assert existing_files(db_session, staged_file_ids) == set()
    assert synced_plugins(db_session, marketplace.id) == {}
    assert reload(db_session, marketplace).last_synced_revision is None


def test_a_plugin_deleted_during_the_sync_fails_the_sync(
    db_session: Session,
    users: tuple[User, User, User],
    fake_github: FakeGitHub,
    connections: Connections,  # noqa: ARG001
    marketplace_ids: list[Any],
    staged_file_ids: list[str],
) -> None:
    owner = users[0]
    fake_github.push(OWNER, REPO, plugin_files("alpha", "beta"))
    marketplace = make_marketplace(
        db_session, marketplace_ids, login=owner, owner=owner
    )
    sync.sync_marketplace(marketplace.id, full=True)
    revision = reload(db_session, marketplace).last_synced_revision
    alpha_id = synced_plugins(db_session, marketplace.id)["alpha"].id
    # beta changes, so the read stores a bundle; alpha does not.
    files = plugin_files("alpha", "beta")
    files["plugins/beta/skills/beta/SKILL.md"] += b"changed"
    fake_github.push(OWNER, REPO, files)
    staged_file_ids.clear()
    real_apply = sync.apply_marketplace_sync__no_commit

    def delete_alpha_then_apply(**kwargs: Any) -> MarketplaceSyncResult:
        plugin = lock_plugin(alpha_id, db_session)
        assert plugin is not None
        file_ids = delete_skill(plugin, db_session)
        db_session.commit()
        for file_id in file_ids:
            delete_bundle_blob(get_default_file_store(), file_id)
        return real_apply(**kwargs)

    with patch.object(
        sync, "apply_marketplace_sync__no_commit", delete_alpha_then_apply
    ):
        result = sync.sync_marketplace(marketplace.id, full=True)

    assert result.status == MarketplaceSyncStatus.FAILED
    stored = reload(db_session, marketplace)
    assert stored.last_error == MARKETPLACE_CHANGED_DURING_SYNC
    assert stored.last_synced_revision == revision
    assert len(staged_file_ids) == 1
    assert existing_files(db_session, staged_file_ids) == set()
    assert set(synced_plugins(db_session, marketplace.id)) == {"beta"}


@pytest.mark.parametrize("personal", [True, False], ids=["personal", "company"])
def test_a_sync_stores_at_most_the_skill_write_limit(
    db_session: Session,
    users: tuple[User, User, User],
    fake_github: FakeGitHub,
    connections: Connections,  # noqa: ARG001
    marketplace_ids: list[Any],
    monkeypatch: pytest.MonkeyPatch,
    personal: bool,
) -> None:
    owner = users[0]
    fake_github.push(OWNER, REPO, plugin_files("alpha", "delta"))
    marketplace = make_marketplace(
        db_session, marketplace_ids, login=owner, owner=owner if personal else None
    )
    sync.sync_marketplace(marketplace.id, full=True)
    alpha_version = synced_plugins(db_session, marketplace.id)[
        "alpha"
    ].current_version_id
    # alpha changes and beta is new, and both fit; gamma passes the limit, so
    # the read stops there: epsilon is small and delta is unchanged.
    files = plugin_files("alpha", "beta", "gamma", "epsilon", "delta")
    for name in ("alpha", "beta", "gamma"):
        files[f"plugins/{name}/skills/{name}/data.txt"] = b"x" * 10_000
    fake_github.push(OWNER, REPO, files)
    monkeypatch.setattr(
        sync, "SYNC_BUDGET", sync.SYNC_BUDGET.model_copy(update={"max_bytes": 25_000})
    )

    result = sync.sync_marketplace(marketplace.id, full=True)

    assert result.status == MarketplaceSyncStatus.APPLIED
    assert result.blocked == ["gamma", "epsilon", "delta"]
    assert [
        (item["key"], item["status"], item["reason_code"])
        for item in reload(db_session, marketplace).last_sync_result or []
    ] == [
        ("alpha", "ok", None),
        ("beta", "ok", None),
        ("gamma", "blocked", "sync_limit"),
        ("epsilon", "blocked", "sync_limit"),
        ("delta", "blocked", "sync_limit"),
    ]
    plugins = synced_plugins(db_session, marketplace.id)
    assert set(plugins) == {"alpha", "beta", "delta"}
    assert plugins["alpha"].current_version_id != alpha_version

    assert sync.sync_marketplace(marketplace.id, full=True).blocked == []
    assert set(synced_plugins(db_session, marketplace.id)) == {
        "alpha",
        "beta",
        "gamma",
        "epsilon",
        "delta",
    }


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """The read and sync clock, which only a test moves."""
    now = [0.0]
    monkeypatch.setattr(reader, "monotonic", lambda: now[0])
    monkeypatch.setattr(sync, "monotonic", lambda: now[0])
    return now


def _slow_marketplace_download(
    monkeypatch: pytest.MonkeyPatch, clock: list[float], seconds: float
) -> None:
    real_fetch = GitHubMarketplaceAdapter.fetch

    def fetch(adapter: GitHubMarketplaceAdapter, revision: str) -> bytes:
        archive = real_fetch(adapter, revision)
        clock[0] += seconds
        return archive

    monkeypatch.setattr(GitHubMarketplaceAdapter, "fetch", fetch)


def _slow_catalog_load(
    monkeypatch: pytest.MonkeyPatch, clock: list[float], seconds: float
) -> None:
    real_ids = sync.synced_plugin_ids

    def synced_plugin_ids(marketplace_id: UUID, db_session: Session) -> dict[str, UUID]:
        plugin_ids = real_ids(marketplace_id, db_session)
        clock[0] += seconds
        return plugin_ids

    monkeypatch.setattr(sync, "synced_plugin_ids", synced_plugin_ids)


@pytest.mark.parametrize("slow_step", [_slow_catalog_load, _slow_marketplace_download])
def test_the_read_time_counts_the_catalog_load_and_marketplace_download(
    db_session: Session,
    users: tuple[User, User, User],
    fake_github: FakeGitHub,
    connections: Connections,  # noqa: ARG001
    marketplace_ids: list[Any],
    monkeypatch: pytest.MonkeyPatch,
    clock: list[float],
    slow_step: Callable[[pytest.MonkeyPatch, list[float], float], None],
) -> None:
    owner = users[0]
    fake_github.push(OWNER, REPO, plugin_files("alpha"))
    marketplace = make_marketplace(
        db_session, marketplace_ids, login=owner, owner=owner
    )
    slow_step(monkeypatch, clock, sync.SYNC_BUDGET.seconds + 1)

    result = sync.sync_marketplace(marketplace.id, full=True)

    assert result.blocked == ["alpha"]
    assert [
        (item["key"], item["reason_code"])
        for item in reload(db_session, marketplace).last_sync_result or []
    ] == [("alpha", "sync_limit")]


def test_entries_settled_by_the_manifest_do_not_count_as_read(
    db_session: Session,
    users: tuple[User, User, User],
    fake_github: FakeGitHub,
    connections: Connections,  # noqa: ARG001
    marketplace_ids: list[Any],
    monkeypatch: pytest.MonkeyPatch,
    clock: list[float],
) -> None:
    owner = users[0]
    files = plugin_files("alpha")
    files[CLAUDE] = catalog_with(
        [
            {"name": "npm", "source": {"source": "npm", "package": "x"}},
            {"name": "alpha", "source": "./plugins/alpha"},
        ]
    )
    fake_github.push(OWNER, REPO, files)
    marketplace = make_marketplace(
        db_session, marketplace_ids, login=owner, owner=owner
    )
    _slow_marketplace_download(monkeypatch, clock, sync.SYNC_BUDGET.seconds + 1)

    result = sync.sync_marketplace(marketplace.id, full=True)

    assert "alpha" in result.blocked
    assert not result.more_to_store


def test_a_fetch_batch_that_ends_past_the_deadline_is_built(
    db_session: Session,
    users: tuple[User, User, User],
    fake_github: FakeGitHub,
    connections: Connections,  # noqa: ARG001
    marketplace_ids: list[Any],
    monkeypatch: pytest.MonkeyPatch,
    clock: list[float],
) -> None:
    owner = users[0]
    _push_remote_marketplace(fake_github, ["one", "two"], pinned={"one", "two"})
    marketplace = make_marketplace(
        db_session, marketplace_ids, login=owner, owner=owner
    )
    real_fetch = GitHubMarketplaceAdapter.fetch_remote

    def slow_fetch(
        adapter: GitHubMarketplaceAdapter, source: GitHubRepoSource
    ) -> RepositoryArchive:
        archive = real_fetch(adapter, source)
        clock[0] += sync.SYNC_BUDGET.seconds + 1
        return archive

    monkeypatch.setattr(GitHubMarketplaceAdapter, "fetch_remote", slow_fetch)
    monkeypatch.setattr(reader, "REMOTE_REPOSITORY_FETCH_WORKERS", 1)

    result = sync.sync_marketplace(marketplace.id, full=True)

    assert result.blocked == ["two"]
    assert [
        (item["key"], item["status"], item["reason_code"])
        for item in reload(db_session, marketplace).last_sync_result or []
    ] == [("one", "ok", None), ("two", "blocked", "sync_limit")]
    assert set(synced_plugins(db_session, marketplace.id)) == {"one"}


def test_a_fetch_batch_that_builds_into_the_apply_reserve_defers_the_rest(
    db_session: Session,
    users: tuple[User, User, User],
    fake_github: FakeGitHub,
    connections: Connections,  # noqa: ARG001
    marketplace_ids: list[Any],
    monkeypatch: pytest.MonkeyPatch,
    clock: list[float],
) -> None:
    """A batch that ends near the hard limit stops building before the
    apply's reserve, so the run stores what it built instead of failing."""
    owner = users[0]
    _push_remote_marketplace(fake_github, ["one", "two"], pinned={"one", "two"})
    marketplace = make_marketplace(
        db_session, marketplace_ids, login=owner, owner=owner
    )
    reserve = sync.SYNC_APPLY_RESERVE_SECONDS
    build_seconds = sync.SYNC_MAX_SECONDS - reserve
    real_fetch = GitHubMarketplaceAdapter.fetch_remote
    real_build = reader.build_entry_bundle

    def slow_fetch(
        adapter: GitHubMarketplaceAdapter, source: GitHubRepoSource
    ) -> RepositoryArchive:
        archive = real_fetch(adapter, source)
        clock[0] = max(clock[0], build_seconds - 1)
        return archive

    def slow_build(*args: Any, **kwargs: Any) -> reader.BuiltEntry:
        clock[0] += reserve / 2 + 1
        return real_build(*args, **kwargs)

    monkeypatch.setattr(GitHubMarketplaceAdapter, "fetch_remote", slow_fetch)
    monkeypatch.setattr(reader, "build_entry_bundle", slow_build)
    lock = get_cache_backend().lock(f"test-marketplace-lock-{uuid4()}", timeout=60)
    assert lock.acquire(blocking=False)
    try:
        result = sync.sync_marketplace(marketplace.id, lock, full=True)
    finally:
        lock.release()

    assert result.status == MarketplaceSyncStatus.APPLIED
    assert result.blocked == ["two"]
    assert result.more_to_store
    assert set(synced_plugins(db_session, marketplace.id)) == {"one"}


def test_a_sync_stores_more_files_than_the_skill_write_limit(
    db_session: Session,
    users: tuple[User, User, User],
    fake_github: FakeGitHub,
    connections: Connections,  # noqa: ARG001
    marketplace_ids: list[Any],
) -> None:
    owner = users[0]
    files = plugin_files("alpha", "beta")
    for name in ("alpha", "beta"):
        for index in range(SKILL_WRITE_MAX_FILES // 2):
            files[f"plugins/{name}/skills/{name}/notes/{index}.md"] = b"note"
    fake_github.push(OWNER, REPO, files)
    marketplace = make_marketplace(
        db_session, marketplace_ids, login=owner, owner=owner
    )

    assert sync.sync_marketplace(marketplace.id, full=True).blocked == []
    plugins = synced_plugins(db_session, marketplace.id)
    assert set(plugins) == {"alpha", "beta"}
    for name, plugin in plugins.items():
        version = db_session.get(PluginVersion, plugin.current_version_id)
        assert version is not None and version.file_manifest is not None
        assert {entry["path"] for entry in version.file_manifest} >= {
            f"skills/{name}/notes/{index}.md"
            for index in range(SKILL_WRITE_MAX_FILES // 2)
        }


def test_a_sync_past_its_time_records_an_error_and_a_lost_lock_does_not(
    db_session: Session,
    users: tuple[User, User, User],
    fake_github: FakeGitHub,
    connections: Connections,  # noqa: ARG001
    marketplace_ids: list[Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner = users[0]
    fake_github.push(OWNER, REPO, plugin_files("alpha"))
    marketplace = make_marketplace(
        db_session, marketplace_ids, login=owner, owner=owner
    )
    cache = get_cache_backend()

    lost = cache.lock(f"test-marketplace-lock-{uuid4()}", timeout=60)
    assert lost.acquire(blocking=False)
    lost.release()
    assert sync.sync_marketplace(marketplace.id, lost, full=True).status == (
        MarketplaceSyncStatus.FAILED
    )
    assert reload(db_session, marketplace).last_error is None

    held = cache.lock(f"test-marketplace-lock-{uuid4()}", timeout=60)
    assert held.acquire(blocking=False)
    monkeypatch.setattr(sync, "SYNC_MAX_SECONDS", -1)
    try:
        assert sync.sync_marketplace(marketplace.id, held, full=True).status == (
            MarketplaceSyncStatus.FAILED
        )
    finally:
        held.release()
    assert reload(db_session, marketplace).last_error == sync.SYNC_TIMEOUT_ERROR
    assert synced_plugins(db_session, marketplace.id) == {}


def test_login_user_gone(
    db_session: Session,
    users: tuple[User, User, User],
    fake_github: FakeGitHub,
    connections: Connections,  # noqa: ARG001
    marketplace_ids: list[Any],
) -> None:
    owner, login, _ = users
    fake_github.push(OWNER, REPO, plugin_files("alpha"))
    marketplace = make_marketplace(db_session, marketplace_ids, login=login, owner=None)
    login_row = db_session.get(User, login.id)
    assert login_row is not None
    login_row.is_active = False
    db_session.commit()
    assert (
        sync.sync_marketplace(marketplace.id, full=True).status
        == MarketplaceSyncStatus.FAILED
    )
    assert reload(db_session, marketplace).last_error == sync.LOGIN_GONE_ERROR
    assert owner.id != login.id


def test_entry_with_mcp_server_has_a_need(
    db_session: Session,
    users: tuple[User, User, User],
    fake_github: FakeGitHub,
    connections: Connections,  # noqa: ARG001
    marketplace_ids: list[Any],
) -> None:
    owner = users[0]
    fake_github.push(
        OWNER,
        REPO,
        {
            CLAUDE: catalog_with(
                [
                    {
                        "name": "linear",
                        "source": "./linear",
                        "mcpServers": {
                            "linear": {
                                "type": "http",
                                "url": "https://mcp.linear.example/mcp",
                            }
                        },
                    }
                ]
            ),
            "linear/README.md": b"Linear\n",
        },
    )
    marketplace = make_marketplace(
        db_session, marketplace_ids, login=owner, owner=owner
    )
    sync.sync_marketplace(marketplace.id, full=True)
    plugin = synced_plugins(db_session, marketplace.id)["linear"]
    version = db_session.get(PluginVersion, plugin.current_version_id)
    assert version is not None
    assert [need["name"] for need in version.needs or []] == ["linear"]
    assert json.loads(json.dumps(version.manifest))["name"] == "linear"


def test_personal_sync_leaves_new_plugins_and_integrations_off(
    db_session: Session,
    users: tuple[User, User, User],
    fake_github: FakeGitHub,
    connections: Connections,  # noqa: ARG001
    marketplace_ids: list[Any],
) -> None:
    owner = users[0]
    integration, _ = make_mcp_integration(db_session, server_url=_MCP_URL)
    give_access(db_session, [integration])
    integration_id = integration.id
    db_session.execute(
        delete(UserIntegrationPreference).where(
            UserIntegrationPreference.user_id == owner.id
        )
    )
    db_session.commit()
    try:
        files = plugin_files("alpha")
        files["plugins/alpha/.mcp.json"] = json.dumps(
            {"mcpServers": {"main": {"type": "http", "url": _MCP_URL}}}
        ).encode()
        fake_github.push(OWNER, REPO, files)
        marketplace = make_marketplace(
            db_session, marketplace_ids, login=owner, owner=owner
        )

        result = sync.sync_marketplace(marketplace.id, full=True)

        assert result.status == MarketplaceSyncStatus.APPLIED
        db_session.expire_all()
        plugin = synced_plugins(db_session, marketplace.id)["alpha"]
        owner_row = db_session.get(User, owner.id)
        assert owner_row is not None
        assert not skill_user_states(owner_row, [plugin.id], db_session)[
            plugin.id
        ].enabled
        assert (
            db_session.scalar(
                select(UserIntegrationPreference.enabled).where(
                    UserIntegrationPreference.user_id == owner.id,
                    UserIntegrationPreference.integration_id == integration_id,
                )
            )
            is None
        )
    finally:
        delete_integrations(db_session, [integration_id])
