import hashlib
import json
from collections.abc import Iterator
from typing import Any
from unittest.mock import patch
from uuid import UUID

import pytest
from fastapi import BackgroundTasks
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from onyx.auth.permissions import has_global_permission
from onyx.db.enums import Permission, PluginInstallationPolicy
from onyx.db.models import Marketplace, User, User__UserGroup
from onyx.db.skill import (
    SkillUserState,
    list_chat_skills,
    set_skill_enabled_for_user,
    skill_user_states,
)
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.server.features.skill import marketplace_api as api
from onyx.server.features.skill.marketplace_models import (
    MarketplaceCreateRequest,
    MarketplaceDefaultAccessRequest,
    MarketplaceScope,
    MarketplaceSourceRequest,
)
from onyx.skills.marketplace import reader, sync
from onyx.skills.marketplace.models import MarketplaceEntryStatus
from onyx.skills.models import PluginUnusedPart
from tests.external_dependency_unit.craft.db_helpers import make_skill, make_user
from tests.external_dependency_unit.craft.fake_github import FakeGitHub
from tests.external_dependency_unit.craft.marketplace.helpers import (
    OWNER,
    REPO,
    Connections,
    catalog_with,
    existing_files,
    http_request,
    make_marketplace,
    plugin_files,
    synced_plugins,
)
from tests.external_dependency_unit.permission_grants import (
    delete_grant_group,
    grant_through_group,
)
from tests.unit.onyx.skills.marketplace_fixtures import CLAUDE, skill_md


@pytest.fixture
def enqueued(marketplace_ids: list[UUID]) -> Iterator[list[UUID]]:
    ids: list[UUID] = []

    def run_now(marketplace_id: UUID, _tasks: BackgroundTasks) -> None:
        ids.append(marketplace_id)
        if marketplace_id not in marketplace_ids:
            marketplace_ids.append(marketplace_id)
        sync.run_marketplace_sync(marketplace_id, full=True)

    with patch.object(sync, "enqueue_marketplace_sync", run_now):
        yield ids


@pytest.fixture
def manager(db_session: Session, created_user_ids: list[UUID]) -> User:
    user = make_user(db_session, is_admin=True)
    db_session.commit()
    created_user_ids.append(user.id)
    assert has_global_permission(user, Permission.MANAGE_PLUGINS)
    return user


def _fresh(db_session: Session, user: User) -> User:
    db_session.expire_all()
    row = db_session.get(User, user.id)
    assert row is not None
    return row


def _create(
    db_session: Session,
    user: User,
    scope: MarketplaceScope,
    **fields: Any,
) -> UUID:
    return api.create_marketplace(
        http_request(),
        MarketplaceCreateRequest(repository=f"{OWNER}/{REPO}", scope=scope, **fields),
        BackgroundTasks(),
        _fresh(db_session, user),
        db_session,
    ).id


def test_preview_reads_without_writing(
    db_session: Session,
    users: tuple[User, User, User],
    fake_github: FakeGitHub,
    connections: Connections,  # noqa: ARG001
) -> None:
    files = plugin_files("alpha")
    files[CLAUDE] = json.dumps(
        {
            "name": "acme-tools",
            "plugins": [
                {"name": "alpha", "source": "./plugins/alpha"},
                {
                    "name": "linear",
                    "source": "./linear",
                    "mcpServers": {
                        "linear": {"type": "http", "url": "https://mcp.lin.example/mcp"}
                    },
                },
                {"name": "npm", "source": {"source": "npm", "package": "x"}},
            ],
        }
    ).encode()
    files["linear/skills/triage/SKILL.md"] = skill_md("triage")
    revision = fake_github.push(OWNER, REPO, files)
    preview = api.preview_marketplace(
        MarketplaceSourceRequest(repository=f"https://github.com/{OWNER}/{REPO}"),
        _fresh(db_session, users[0]),
        db_session,
    )
    assert preview.status == "complete"
    assert preview.revision == revision
    assert preview.name == "acme-tools"
    entries = {entry.key: entry for entry in preview.entries}
    assert entries["alpha"].status == MarketplaceEntryStatus.OK
    assert [skill.name for skill in entries["alpha"].skills] == ["alpha"]
    assert [need.name for need in entries["linear"].needs] == ["linear"]
    assert entries["npm"].status == MarketplaceEntryStatus.NOT_SUPPORTED

    fake_github.push(OWNER, REPO, {CLAUDE: b"[]"})
    failed = api.preview_marketplace(
        MarketplaceSourceRequest(repository=f"{OWNER}/{REPO}"),
        _fresh(db_session, users[0]),
        db_session,
    )
    assert failed.status == "failed"
    assert failed.reason is not None


def test_preview_reads_the_skill_folders_that_plugin_json_names(
    db_session: Session,
    users: tuple[User, User, User],
    fake_github: FakeGitHub,
    connections: Connections,  # noqa: ARG001
) -> None:
    """The 'skills' field of plugin.json adds folders to skills/, and an
    entry's 'skills' adds to the folders of plugin.json."""
    fake_github.push(
        OWNER,
        REPO,
        {
            CLAUDE: catalog_with(
                [
                    {"name": "engineering", "source": "./engineering"},
                    {"name": "kit", "source": "./kit", "skills": ["./extra"]},
                ]
            ),
            "engineering/.claude-plugin/plugin.json": json.dumps(
                {
                    "name": "engineering",
                    "skills": ["./skills/engineering/", "./evaluate"],
                }
            ).encode(),
            "engineering/skills/review/SKILL.md": skill_md("review"),
            "engineering/skills/engineering/tdd/SKILL.md": skill_md("tdd"),
            "engineering/skills/engineering/triage/SKILL.md": skill_md("triage"),
            "engineering/evaluate/SKILL.md": skill_md("evaluate"),
            "engineering/drafts/old/SKILL.md": skill_md("old"),
            "kit/.claude-plugin/plugin.json": json.dumps(
                {"name": "kit", "skills": "./base"}
            ).encode(),
            "kit/base/SKILL.md": skill_md("base"),
            "kit/extra/SKILL.md": skill_md("extra"),
        },
    )

    preview = api.preview_marketplace(
        MarketplaceSourceRequest(repository=f"{OWNER}/{REPO}"),
        _fresh(db_session, users[0]),
        db_session,
    )

    entries = {entry.key: entry for entry in preview.entries}
    engineering = entries["engineering"]
    assert engineering.status == MarketplaceEntryStatus.OK
    assert sorted(skill.name for skill in engineering.skills) == [
        "evaluate",
        "review",
        "tdd",
        "triage",
    ]
    assert engineering.warnings == []
    kit = entries["kit"]
    assert kit.status == MarketplaceEntryStatus.OK
    assert sorted(skill.name for skill in kit.skills) == ["base", "extra"]


def test_preview_reads_only_the_marketplace_and_agrees_with_the_sync(
    db_session: Session,
    users: tuple[User, User, User],
    fake_github: FakeGitHub,
    connections: Connections,  # noqa: ARG001
    marketplace_ids: list[UUID],
) -> None:
    owner = users[0]
    fake_github.push(
        "upstream", "remote", {"skills/remote/SKILL.md": skill_md("remote")}
    )
    files = plugin_files("alpha")
    files[CLAUDE] = catalog_with(
        [
            {"name": "alpha", "source": "./plugins/alpha"},
            {
                "name": "remote",
                "source": {"source": "github", "repo": "upstream/remote"},
            },
            {"name": "gone", "source": {"source": "github", "repo": "upstream/gone"}},
            {"name": "missing", "source": "./plugins/missing"},
            {"name": "npm", "source": {"source": "npm", "package": "x"}},
        ]
    )
    fake_github.push(OWNER, REPO, files)

    preview = api.preview_marketplace(
        MarketplaceSourceRequest(repository=f"{OWNER}/{REPO}"),
        _fresh(db_session, owner),
        db_session,
    )
    preview_urls = list(fake_github.urls)
    marketplace = make_marketplace(
        db_session, marketplace_ids, login=owner, owner=owner
    )
    sync.sync_marketplace(marketplace.id, full=True)
    detail = api.get_marketplace(
        http_request(), marketplace.id, _fresh(db_session, owner), db_session
    )

    # The preview read only the marketplace repository.
    assert preview_urls
    assert all(f"/{OWNER}/{REPO}" in url for url in preview_urls), preview_urls
    previewed = {entry.key: entry for entry in preview.entries}
    assert {previewed[key].status for key in ("remote", "gone")} == {
        MarketplaceEntryStatus.CHECKED_DURING_SYNC
    }
    assert previewed["remote"].source == "upstream/remote"
    local = [
        (entry.key, entry.status, entry.reason)
        for entry in detail.entries
        if entry.key not in {"remote", "gone"}
    ]
    assert local == [
        (key, previewed[key].status, previewed[key].reason) for key, _, _ in local
    ]
    assert [status for _, status, _ in local] == [
        MarketplaceEntryStatus.OK,
        MarketplaceEntryStatus.BLOCKED,
        MarketplaceEntryStatus.NOT_SUPPORTED,
    ]


def test_preview_shows_entries_past_its_budget_as_checked_during_sync(
    db_session: Session,
    users: tuple[User, User, User],
    fake_github: FakeGitHub,
    connections: Connections,  # noqa: ARG001
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_github.push(
        "upstream", "remote", {"skills/remote/SKILL.md": skill_md("remote")}
    )
    files = plugin_files("alpha", "beta")
    files[CLAUDE] = catalog_with(
        [
            {"name": "alpha", "source": "./plugins/alpha"},
            {"name": "beta", "source": "./plugins/beta"},
            {
                "name": "remote",
                "description": "From another repository.",
                "version": "2.0.0",
                "source": {"source": "github", "repo": "upstream/remote"},
            },
        ]
    )
    fake_github.push(OWNER, REPO, files)
    monkeypatch.setattr(
        api, "PREVIEW_BUDGET", api.PREVIEW_BUDGET.model_copy(update={"max_bytes": 1})
    )

    preview = api.preview_marketplace(
        MarketplaceSourceRequest(repository=f"{OWNER}/{REPO}"),
        _fresh(db_session, users[0]),
        db_session,
    )

    assert [(entry.key, entry.status) for entry in preview.entries] == [
        ("alpha", MarketplaceEntryStatus.CHECKED_DURING_SYNC),
        ("beta", MarketplaceEntryStatus.CHECKED_DURING_SYNC),
        ("remote", MarketplaceEntryStatus.CHECKED_DURING_SYNC),
    ]
    remote = preview.entries[2]
    assert (remote.description, remote.version, remote.source) == (
        "From another repository.",
        "2.0.0",
        "upstream/remote",
    )
    assert preview.entries[0].source is None
    assert [url for url in fake_github.urls if "upstream/remote" in url] == []


def test_not_supported_entries_name_the_parts_onyx_does_not_run(
    db_session: Session,
    users: tuple[User, User, User],
    fake_github: FakeGitHub,
    connections: Connections,  # noqa: ARG001
    marketplace_ids: list[UUID],
) -> None:
    owner = users[0]
    fake_github.push(
        OWNER,
        REPO,
        {
            CLAUDE: catalog_with(
                [
                    {"name": "ruby-lsp", "source": "./ruby-lsp"},
                    {"name": "kit", "source": "./kit"},
                ]
            ),
            "ruby-lsp/.claude-plugin/plugin.json": json.dumps(
                {"name": "ruby-lsp", "lspServers": {"ruby": {"command": "ruby-lsp"}}}
            ).encode(),
            "kit/agents/team.md": b"A team.\n",
            "kit/hooks/hooks.json": json.dumps(
                {
                    "hooks": {
                        "Notification": [
                            {"hooks": [{"type": "command", "command": "x"}]}
                        ]
                    }
                }
            ).encode(),
        },
    )
    preview = api.preview_marketplace(
        MarketplaceSourceRequest(repository=f"{OWNER}/{REPO}"),
        _fresh(db_session, owner),
        db_session,
    )
    expected = {
        "ruby-lsp": [PluginUnusedPart.LSP_SERVERS],
        "kit": [PluginUnusedPart.AGENTS, PluginUnusedPart.HOOKS],
    }
    assert {entry.key: entry.unused_parts for entry in preview.entries} == expected

    marketplace = make_marketplace(
        db_session, marketplace_ids, login=owner, owner=owner
    )
    sync.sync_marketplace(marketplace.id, full=True)
    detail = api.get_marketplace(
        http_request(), marketplace.id, _fresh(db_session, owner), db_session
    )
    assert {entry.key: entry.unused_parts for entry in detail.entries} == expected


def test_preview_builds_with_no_open_transaction(
    db_session: Session,
    users: tuple[User, User, User],
    fake_github: FakeGitHub,
    connections: Connections,  # noqa: ARG001
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_github.push(OWNER, REPO, plugin_files("alpha", "beta"))
    in_transaction: list[bool] = []
    real_build = reader.build_entry_bundle

    def recording_build(*args: Any, **kwargs: Any) -> Any:
        in_transaction.append(db_session.in_transaction())
        return real_build(*args, **kwargs)

    monkeypatch.setattr(reader, "build_entry_bundle", recording_build)

    preview = api.preview_marketplace(
        MarketplaceSourceRequest(repository=f"{OWNER}/{REPO}"),
        _fresh(db_session, users[0]),
        db_session,
    )

    assert [entry.status for entry in preview.entries] == [
        MarketplaceEntryStatus.OK
    ] * 2
    assert in_transaction == [False, False]


def test_preview_reads_a_folder_url_and_a_schemeless_url(
    db_session: Session,
    users: tuple[User, User, User],
    fake_github: FakeGitHub,
    connections: Connections,  # noqa: ARG001
) -> None:
    files = {
        f"market/{path}": content for path, content in plugin_files("alpha").items()
    }
    fake_github.push(OWNER, REPO, files, ref="release/1.0")
    preview = api.preview_marketplace(
        MarketplaceSourceRequest(
            repository=f"https://github.com/{OWNER}/{REPO}/tree/release/1.0/market"
        ),
        _fresh(db_session, users[0]),
        db_session,
    )
    assert (preview.status, preview.ref, preview.folder) == (
        "complete",
        "release/1.0",
        "market",
    )

    fake_github.push(OWNER, REPO, plugin_files("alpha"))
    schemeless = api.preview_marketplace(
        MarketplaceSourceRequest(repository=f"github.com/{OWNER}/{REPO}.git"),
        _fresh(db_session, users[0]),
        db_session,
    )
    assert schemeless.status == "complete"

    with pytest.raises(OnyxError) as exc:
        api.preview_marketplace(
            MarketplaceSourceRequest(repository=f"{OWNER}/{REPO}", ref="gone"),
            _fresh(db_session, users[0]),
            db_session,
        )
    assert exc.value.detail == f"The branch or folder 'gone' is not in {OWNER}/{REPO}."

    fake_github.rate_limit_reset = 1_800_000_000
    with pytest.raises(OnyxError) as exc:
        api.preview_marketplace(
            MarketplaceSourceRequest(repository=f"{OWNER}/{REPO}"),
            _fresh(db_session, users[0]),
            db_session,
        )
    assert exc.value.error_code == OnyxErrorCode.RATE_LIMITED
    assert exc.value.detail == (
        "GitHub's API rate limit has been reached. It resets at 08:00 UTC. "
        "Connect GitHub to raise the limit."
    )
    assert exc.value.extra == {"reset_at": "2027-01-15T08:00:00+00:00"}


def test_scope_and_owner_rules(
    db_session: Session,
    users: tuple[User, User, User],
    manager: User,
    fake_github: FakeGitHub,
    connections: Connections,  # noqa: ARG001
    enqueued: list[UUID],
) -> None:
    owner, other, _ = users
    fake_github.push(OWNER, REPO, plugin_files("alpha"))

    with pytest.raises(OnyxError) as exc:
        _create(db_session, owner, MarketplaceScope.COMPANY)
    assert exc.value.error_code == OnyxErrorCode.INSUFFICIENT_PERMISSIONS

    personal_id = _create(db_session, owner, MarketplaceScope.PERSONAL)
    assert enqueued == [personal_id]
    preview = api.preview_marketplace(
        MarketplaceSourceRequest(repository=f"{OWNER}/{REPO}"),
        _fresh(db_session, owner),
        db_session,
    )
    assert (preview.added_personal, preview.added_company) == (True, False)
    with pytest.raises(OnyxError) as exc:
        _create(db_session, owner, MarketplaceScope.PERSONAL)
    assert exc.value.error_code == OnyxErrorCode.CONFLICT
    db_session.rollback()

    company_id = _create(
        db_session,
        manager,
        MarketplaceScope.COMPANY,
        default_installation_policy=PluginInstallationPolicy.DEFAULT,
    )
    detail = api.get_marketplace(
        http_request(), personal_id, _fresh(db_session, owner), db_session
    )
    assert detail.scope == MarketplaceScope.PERSONAL
    assert detail.name == "acme-tools"
    assert detail.repository == f"{OWNER}/{REPO}"
    assert [entry.key for entry in detail.entries] == ["alpha"]
    assert detail.entries[0].plugin_id is not None
    assert detail.login_user is not None and detail.login_user.id == owner.id

    with pytest.raises(OnyxError) as exc:
        api.get_marketplace(
            http_request(), personal_id, _fresh(db_session, other), db_session
        )
    assert exc.value.error_code == OnyxErrorCode.NOT_FOUND
    with pytest.raises(OnyxError) as exc:
        api.get_marketplace(
            http_request(), personal_id, _fresh(db_session, manager), db_session
        )
    assert exc.value.error_code == OnyxErrorCode.NOT_FOUND
    with pytest.raises(OnyxError) as exc:
        api.sync_marketplace_now(
            http_request(),
            company_id,
            BackgroundTasks(),
            _fresh(db_session, owner),
            db_session,
        )
    assert exc.value.error_code == OnyxErrorCode.INSUFFICIENT_PERMISSIONS

    owner_list = api.list_marketplaces(
        http_request(), _fresh(db_session, owner), db_session
    )
    assert [
        (item.id, item.can_manage, item.default_installation_policy)
        for item in owner_list.marketplaces
        # Other tests and seed data may share the database.
        if item.id in (personal_id, company_id)
    ] == [
        (personal_id, True, None),
        (company_id, False, PluginInstallationPolicy.DEFAULT),
    ]
    member_view = api.get_marketplace(
        http_request(), company_id, _fresh(db_session, other), db_session
    )
    assert not member_view.can_manage
    manager_list = api.list_marketplaces(
        http_request(), _fresh(db_session, manager), db_session
    )
    assert [
        (item.id, item.can_manage)
        for item in manager_list.marketplaces
        if item.id in (personal_id, company_id)
    ] == [(company_id, True)]

    with pytest.raises(OnyxError) as exc:
        api.create_marketplace(
            http_request(),
            MarketplaceCreateRequest(
                repository=f"https://github.com/{OWNER.upper()}/{REPO.title()}.git",
                scope=MarketplaceScope.PERSONAL,
            ),
            BackgroundTasks(),
            _fresh(db_session, other),
            db_session,
        )
    assert exc.value.error_code == OnyxErrorCode.CONFLICT
    assert exc.value.detail == "Your organization already gets this marketplace."
    db_session.rollback()

    with pytest.raises(OnyxError):
        api.set_marketplace_default_access(
            http_request(),
            personal_id,
            MarketplaceDefaultAccessRequest(
                installation_policy=PluginInstallationPolicy.DEFAULT
            ),
            _fresh(db_session, owner),
            db_session,
        )
    db_session.rollback()
    required = api.set_marketplace_default_access(
        http_request(),
        company_id,
        MarketplaceDefaultAccessRequest(
            installation_policy=PluginInstallationPolicy.REQUIRED
        ),
        _fresh(db_session, manager),
        db_session,
    )
    assert required.default_installation_policy == PluginInstallationPolicy.REQUIRED
    changed = api.set_marketplace_default_access(
        http_request(),
        company_id,
        MarketplaceDefaultAccessRequest(
            installation_policy=PluginInstallationPolicy.NOT_AVAILABLE
        ),
        _fresh(db_session, manager),
        db_session,
    )
    assert changed.default_installation_policy == PluginInstallationPolicy.NOT_AVAILABLE


def test_a_default_branch_url_is_the_same_source(
    db_session: Session,
    users: tuple[User, User, User],
    manager: User,
    fake_github: FakeGitHub,
    connections: Connections,  # noqa: ARG001
    enqueued: list[UUID],  # noqa: ARG001
) -> None:
    fake_github.push(OWNER, REPO, plugin_files("alpha"))
    _create(db_session, manager, MarketplaceScope.COMPANY)
    tree_url = f"https://github.com/{OWNER}/{REPO}/tree/main"

    preview = api.preview_marketplace(
        MarketplaceSourceRequest(repository=tree_url),
        _fresh(db_session, users[0]),
        db_session,
    )
    assert (preview.ref, preview.added_company) == (None, True)
    for user, scope, detail in (
        (manager, MarketplaceScope.COMPANY, "This marketplace is already added."),
        (
            users[0],
            MarketplaceScope.PERSONAL,
            "Your organization already gets this marketplace.",
        ),
    ):
        with pytest.raises(OnyxError) as exc:
            api.create_marketplace(
                http_request(),
                MarketplaceCreateRequest(repository=tree_url, scope=scope),
                BackgroundTasks(),
                _fresh(db_session, user),
                db_session,
            )
        assert exc.value.detail == detail
        db_session.rollback()


def test_a_marketplace_saved_with_the_default_branch_is_the_same_source(
    db_session: Session,
    users: tuple[User, User, User],
    manager: User,
    fake_github: FakeGitHub,
    connections: Connections,  # noqa: ARG001
    enqueued: list[UUID],  # noqa: ARG001
    marketplace_ids: list[UUID],
) -> None:
    fake_github.push(OWNER, REPO, plugin_files("alpha"))
    make_marketplace(db_session, marketplace_ids, login=manager, owner=None, ref="main")

    preview = api.preview_marketplace(
        MarketplaceSourceRequest(repository=f"{OWNER}/{REPO}"),
        _fresh(db_session, users[0]),
        db_session,
    )
    assert preview.added_company
    with pytest.raises(OnyxError) as exc:
        _create(db_session, manager, MarketplaceScope.COMPANY)
    assert exc.value.detail == "This marketplace is already added."


def test_a_tree_url_is_refused_when_github_gives_no_default_branch(
    db_session: Session,
    manager: User,
    fake_github: FakeGitHub,
    connections: Connections,  # noqa: ARG001
    enqueued: list[UUID],  # noqa: ARG001
) -> None:
    fake_github.push(OWNER, REPO, plugin_files("alpha"))
    _create(db_session, manager, MarketplaceScope.COMPANY)

    fake_github.rate_limit_reset = 1_800_000_000
    with pytest.raises(OnyxError) as exc:
        api.create_marketplace(
            http_request(),
            MarketplaceCreateRequest(
                repository=f"https://github.com/{OWNER}/{REPO}/tree/main",
                scope=MarketplaceScope.COMPANY,
            ),
            BackgroundTasks(),
            _fresh(db_session, manager),
            db_session,
        )
    assert exc.value.error_code == OnyxErrorCode.RATE_LIMITED
    db_session.rollback()
    assert (
        db_session.scalar(
            select(func.count())
            .select_from(Marketplace)
            .where(Marketplace.repository == f"{OWNER}/{REPO}")
        )
        == 1
    )


def test_detail_and_full_sync_read_an_unknown_stored_reason_code(
    db_session: Session,
    manager: User,
    fake_github: FakeGitHub,
    marketplace_ids: list[UUID],
) -> None:
    marketplace = make_marketplace(
        db_session, marketplace_ids, login=manager, owner=manager
    )
    marketplace.last_sync_result = [
        {
            "key": "alpha",
            "path": None,
            "status": "blocked",
            "reason": "Previously blocked",
            "reason_code": "retired_code",
        }
    ]
    db_session.commit()
    detail = api.get_marketplace(http_request(), marketplace.id, manager, db_session)
    (entry,) = detail.entries
    assert entry.status == MarketplaceEntryStatus.BLOCKED
    assert entry.reason_code is None
    assert entry.reason == "Previously blocked"

    fake_github.push(OWNER, REPO, plugin_files("alpha"))
    sync.run_marketplace_sync(marketplace.id, full=True)
    db_session.expire_all()
    detail = api.get_marketplace(http_request(), marketplace.id, manager, db_session)
    assert [(entry.key, entry.status) for entry in detail.entries] == [
        ("alpha", MarketplaceEntryStatus.OK)
    ]


def test_sync_replace_login_and_delete(
    db_session: Session,
    manager: User,
    fake_github: FakeGitHub,
    connections: Connections,
    enqueued: list[UUID],  # noqa: ARG001
) -> None:
    names = [f"tool-{index}" for index in range(7)]
    fake_github.push(OWNER, REPO, plugin_files(*names))
    marketplace_id = _create(db_session, manager, MarketplaceScope.COMPANY)
    plugin_ids = {
        key: plugin.id
        for key, plugin in synced_plugins(db_session, marketplace_id).items()
    }
    assert set(plugin_ids) == set(names)

    fake_github.push(OWNER, REPO, plugin_files("tool-0"))
    api.sync_marketplace_now(
        http_request(),
        marketplace_id,
        BackgroundTasks(),
        _fresh(db_session, manager),
        db_session,
    )
    detail = api.get_marketplace(
        http_request(), marketplace_id, _fresh(db_session, manager), db_session
    )
    assert [plugin.name for plugin in detail.plugins] == ["tool-0"]
    assert set(synced_plugins(db_session, marketplace_id)) == {"tool-0"}

    connections.connected.add(manager.id)
    detail = api.replace_marketplace_login(
        http_request(),
        marketplace_id,
        BackgroundTasks(),
        _fresh(db_session, manager),
        db_session,
    )
    assert detail.login_user is not None and detail.login_user.id == manager.id
    assert detail.login_has_github
    assert (
        synced_plugins(db_session, marketplace_id)["tool-0"].id == plugin_ids["tool-0"]
    )

    api.delete_marketplace(
        http_request(), marketplace_id, _fresh(db_session, manager), db_session
    )
    assert synced_plugins(db_session, marketplace_id) == {}
    with pytest.raises(OnyxError) as exc:
        api.get_marketplace(
            http_request(), marketplace_id, _fresh(db_session, manager), db_session
        )
    assert exc.value.error_code == OnyxErrorCode.NOT_FOUND


def test_a_sync_and_a_login_change_need_create_plugins(
    db_session: Session,
    users: tuple[User, User, User],
    fake_github: FakeGitHub,
    connections: Connections,  # noqa: ARG001
    enqueued: list[UUID],
    enable_ee: None,  # noqa: ARG001 -- CE gives each user create:plugins
) -> None:
    owner, _, _ = users
    fake_github.push(OWNER, REPO, plugin_files("alpha"))
    personal_id = _create(db_session, owner, MarketplaceScope.PERSONAL)
    # Only basic access: the owner leaves the default groups for a group that
    # grants nothing else.
    db_session.execute(
        delete(User__UserGroup).where(User__UserGroup.user_id == owner.id)
    )
    group = grant_through_group(db_session, owner, [Permission.BASIC_ACCESS])
    db_session.commit()
    try:
        # Both start a sync, and a sync can add plugins.
        for route in (api.sync_marketplace_now, api.replace_marketplace_login):
            with pytest.raises(OnyxError) as exc:
                route(
                    http_request(),
                    personal_id,
                    BackgroundTasks(),
                    _fresh(db_session, owner),
                    db_session,
                )
            assert exc.value.error_code == OnyxErrorCode.INSUFFICIENT_PERMISSIONS
        assert enqueued == [personal_id]
    finally:
        db_session.rollback()
        delete_grant_group(db_session, group.id)
        db_session.commit()


def test_delete_removes_bundle_files(
    db_session: Session,
    users: tuple[User, User, User],
    fake_github: FakeGitHub,
    connections: Connections,  # noqa: ARG001
    enqueued: list[UUID],  # noqa: ARG001
    staged_file_ids: list[str],
) -> None:
    owner = users[0]
    fake_github.push(OWNER, REPO, plugin_files("alpha", "beta"))
    marketplace_id = _create(db_session, owner, MarketplaceScope.PERSONAL)
    assert len(existing_files(db_session, staged_file_ids)) == 2
    api.delete_marketplace(
        http_request(), marketplace_id, _fresh(db_session, owner), db_session
    )
    assert existing_files(db_session, staged_file_ids) == set()


def test_replace_login_without_github_clears_a_gone_login(
    db_session: Session,
    users: tuple[User, User, User],
    manager: User,
    fake_github: FakeGitHub,
    enqueued: list[UUID],  # noqa: ARG001
) -> None:
    gone = users[2]
    fake_github.push(OWNER, REPO, plugin_files("alpha"))
    marketplace_id = _create(db_session, manager, MarketplaceScope.COMPANY)
    gone_row = _fresh(db_session, gone)
    gone_row.is_active = False
    row = db_session.get(Marketplace, marketplace_id)
    assert row is not None
    row.login_user_id = gone.id
    db_session.commit()
    api.sync_marketplace_now(
        http_request(),
        marketplace_id,
        BackgroundTasks(),
        _fresh(db_session, manager),
        db_session,
    )
    detail = api.get_marketplace(
        http_request(), marketplace_id, _fresh(db_session, manager), db_session
    )
    assert detail.last_error is not None

    api.replace_marketplace_login(
        http_request(),
        marketplace_id,
        BackgroundTasks(),
        _fresh(db_session, manager),
        db_session,
    )
    detail = api.get_marketplace(
        http_request(), marketplace_id, _fresh(db_session, manager), db_session
    )
    assert detail.login_user is not None and detail.login_user.id == manager.id
    assert not detail.login_has_github
    assert detail.last_error is None
    assert set(synced_plugins(db_session, marketplace_id)) == {"alpha"}


def test_a_required_plugin_and_a_member_skill_with_its_name_both_load(
    db_session: Session,
    users: tuple[User, User, User],
    manager: User,
    fake_github: FakeGitHub,
    connections: Connections,  # noqa: ARG001
    enqueued: list[UUID],  # noqa: ARG001
) -> None:
    member = users[1]
    own = make_skill(db_session, name="alpha", author_user_id=member.id)
    db_session.commit()
    set_skill_enabled_for_user(
        skill_id=own.id,
        enabled=True,
        user=_fresh(db_session, member),
        db_session=db_session,
    )
    db_session.commit()

    fake_github.push(OWNER, REPO, plugin_files("alpha"))
    company_id = _create(db_session, manager, MarketplaceScope.COMPANY)
    synced = synced_plugins(db_session, company_id)["alpha"]
    api.set_marketplace_default_access(
        http_request(),
        company_id,
        MarketplaceDefaultAccessRequest(
            installation_policy=PluginInstallationPolicy.REQUIRED
        ),
        _fresh(db_session, manager),
        db_session,
    )

    states = skill_user_states(
        _fresh(db_session, member), [synced.id, own.id], db_session
    )
    assert states[synced.id] == SkillUserState(
        enabled=True, can_toggle=False, required=True
    )
    assert states[own.id] == SkillUserState(enabled=True, can_toggle=True)
    assert {
        skill.name: skill.plugin_id
        for skill in list_chat_skills(
            db_session, _fresh(db_session, member), with_sandbox=False
        )
        if skill.plugin_id in (synced.id, own.id)
    } == {"alpha:alpha": synced.id, "alpha": own.id}


def _chat_skill_names(db_session: Session, user: User) -> dict[str, UUID | None]:
    return {
        skill.name: skill.plugin_id
        for skill in list_chat_skills(
            db_session, _fresh(db_session, user), with_sandbox=False
        )
    }


def test_two_marketplaces_with_one_plugin_name_load_under_their_names(
    db_session: Session,
    manager: User,
    fake_github: FakeGitHub,
    connections: Connections,  # noqa: ARG001
    enqueued: list[UUID],  # noqa: ARG001
) -> None:
    """A marketplace named Onyx loads, and its prefix is not the built-ins'
    ``onyx`` namespace."""
    other_repo = f"{REPO}-other"
    fake_github.push(OWNER, REPO, plugin_files("alpha"))
    other_files = plugin_files("alpha")
    other_files[CLAUDE] = catalog_with(
        [{"name": "alpha", "source": "./plugins/alpha"}], name="Onyx"
    )
    fake_github.push(OWNER, other_repo, other_files)
    first_id = _create(
        db_session,
        manager,
        MarketplaceScope.COMPANY,
        default_installation_policy=PluginInstallationPolicy.DEFAULT,
    )
    second_id = api.create_marketplace(
        http_request(),
        MarketplaceCreateRequest(
            repository=f"{OWNER}/{other_repo}",
            scope=MarketplaceScope.COMPANY,
            default_installation_policy=PluginInstallationPolicy.DEFAULT,
        ),
        BackgroundTasks(),
        _fresh(db_session, manager),
        db_session,
    ).id
    first = synced_plugins(db_session, first_id)["alpha"]
    second = synced_plugins(db_session, second_id)["alpha"]

    names = _chat_skill_names(db_session, manager)
    assert names["acme-tools:alpha:alpha"] == first.id
    assert names["onyx-marketplace:alpha:alpha"] == second.id
    assert "alpha:alpha" not in names


def test_a_company_copy_of_a_personal_marketplace_takes_its_skill_names(
    db_session: Session,
    manager: User,
    fake_github: FakeGitHub,
    connections: Connections,  # noqa: ARG001
    enqueued: list[UUID],  # noqa: ARG001
) -> None:
    """The same repository as a personal and a company marketplace gives
    one name to both copies of a skill, even with the source in front. The
    company copy keeps the name; the personal copy loads with a suffix."""
    fake_github.push(OWNER, REPO, plugin_files("alpha"))
    personal_id = _create(db_session, manager, MarketplaceScope.PERSONAL)
    personal = synced_plugins(db_session, personal_id)["alpha"]
    set_skill_enabled_for_user(
        skill_id=personal.id,
        enabled=True,
        user=_fresh(db_session, manager),
        db_session=db_session,
    )
    db_session.commit()
    assert _chat_skill_names(db_session, manager)["alpha:alpha"] == personal.id

    company_id = _create(
        db_session,
        manager,
        MarketplaceScope.COMPANY,
        default_installation_policy=PluginInstallationPolicy.DEFAULT,
    )
    company = synced_plugins(db_session, company_id)["alpha"]

    names = _chat_skill_names(db_session, manager)
    assert names["acme-tools:alpha:alpha"] == company.id
    suffix = hashlib.sha256(f"{personal.id}/skills/alpha".encode()).hexdigest()[:6]
    assert names[f"acme-tools:alpha:alpha-{suffix}"] == personal.id


def test_a_basic_token_cannot_manage_company_marketplaces(
    db_session: Session,
    manager: User,
    fake_github: FakeGitHub,
    connections: Connections,  # noqa: ARG001
    enqueued: list[UUID],  # noqa: ARG001
) -> None:
    fake_github.push(OWNER, REPO, plugin_files("alpha"))
    basic = http_request([Permission.BASIC_ACCESS])
    with pytest.raises(OnyxError) as exc:
        api.create_marketplace(
            basic,
            MarketplaceCreateRequest(
                repository=f"{OWNER}/{REPO}", scope=MarketplaceScope.COMPANY
            ),
            BackgroundTasks(),
            _fresh(db_session, manager),
            db_session,
        )
    assert exc.value.error_code == OnyxErrorCode.INSUFFICIENT_PERMISSIONS
    db_session.rollback()

    company_id = _create(db_session, manager, MarketplaceScope.COMPANY)
    view = api.get_marketplace(
        basic, company_id, _fresh(db_session, manager), db_session
    )
    assert not view.can_manage
    with pytest.raises(OnyxError) as exc:
        api.delete_marketplace(
            basic, company_id, _fresh(db_session, manager), db_session
        )
    assert exc.value.error_code == OnyxErrorCode.INSUFFICIENT_PERMISSIONS
