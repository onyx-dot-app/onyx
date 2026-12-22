from collections.abc import Iterator
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from fastapi import BackgroundTasks
from pydantic import JsonValue
from sqlalchemy.orm import Session

from onyx.background.celery.tasks.marketplace_sync.tasks import sync_marketplace_task
from onyx.background.celery.versioned_apps.client import app as celery_app
from onyx.cache.factory import get_cache_backend
from onyx.cache.interface import CacheLock
from onyx.configs.constants import OnyxCeleryTask
from onyx.db.models import Marketplace, PluginVersion, User
from onyx.db.plugin import lock_plugin
from onyx.db.skill import delete_skill
from onyx.file_store.staging import delete_files_best_effort
from onyx.server.features.skill import marketplace_api as api
from onyx.skills.marketplace import reader, sync
from onyx.skills.marketplace.models import (
    MarketplaceSyncResult,
    MarketplaceSyncStatus,
)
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
    reload,
    synced_plugins,
)
from tests.unit.onyx.skills.marketplace_fixtures import CLAUDE, skill_md


def _hold_lock(marketplace_id: Any) -> CacheLock:
    lock = get_cache_backend().lock(f"marketplace_sync:{marketplace_id}", timeout=60)
    assert lock.acquire(blocking=False)
    return lock


@pytest.fixture
def send_task() -> Iterator[MagicMock]:
    with (
        patch.object(sync, "DISABLE_VECTOR_DB", False),
        patch.object(celery_app, "send_task") as sent,
    ):
        yield sent


def test_sync_now_during_a_sync_does_nothing(
    db_session: Session,
    users: tuple[User, User, User],
    fake_github: FakeGitHub,
    connections: Connections,  # noqa: ARG001
    marketplace_ids: list[Any],
    send_task: MagicMock,
) -> None:
    owner = users[0]
    fake_github.push(OWNER, REPO, plugin_files("alpha"))
    marketplace = make_marketplace(
        db_session, marketplace_ids, login=owner, owner=owner
    )

    lock = _hold_lock(marketplace.id)
    try:
        sync.run_marketplace_sync(marketplace.id, full=True)
    finally:
        lock.release()
    assert synced_plugins(db_session, marketplace.id) == {}

    real_sync = sync.sync_marketplace
    during: list[bool] = []

    def sync_and_click_sync_now(
        marketplace_id: Any, lock: CacheLock | None = None, *, full: bool
    ) -> MarketplaceSyncResult:
        result = real_sync(marketplace_id, lock, full=full)
        if not during:
            fake_github.push(OWNER, REPO, plugin_files("alpha", "beta"))
            view = api.sync_marketplace_now(
                http_request(), marketplace_id, BackgroundTasks(), owner, db_session
            )
            during.append(view.syncing)
        return result

    with patch.object(sync, "sync_marketplace", sync_and_click_sync_now):
        task_kwargs = {
            "marketplace_id": str(marketplace.id),
            "tenant_id": "public",
            "full": True,
        }
        sync_marketplace_task.run(**task_kwargs)
    assert during == [True]
    assert send_task.call_args_list == []
    assert set(synced_plugins(db_session, marketplace.id)) == {"alpha"}
    assert not api.get_marketplace(
        http_request(), marketplace.id, owner, db_session
    ).syncing


def test_a_push_during_a_sync_syncs_again_after_it(
    db_session: Session,
    users: tuple[User, User, User],
    fake_github: FakeGitHub,
    connections: Connections,  # noqa: ARG001
    marketplace_ids: list[Any],
    send_task: MagicMock,
) -> None:
    owner = users[0]
    fake_github.push(OWNER, REPO, plugin_files("alpha"))
    marketplace = make_marketplace(
        db_session, marketplace_ids, login=owner, owner=owner
    )
    real_sync = sync.sync_marketplace
    pushed: list[bool] = []

    def sync_then_push(
        marketplace_id: Any, lock: CacheLock | None = None, *, full: bool
    ) -> MarketplaceSyncResult:
        result = real_sync(marketplace_id, lock, full=full)
        if not pushed:
            fake_github.push(OWNER, REPO, plugin_files("alpha", "beta"))
            sync.request_marketplace_sync_after_push(marketplace_id, BackgroundTasks())
            pushed.append(True)
        return result

    with patch.object(sync, "sync_marketplace", sync_then_push):
        sync.run_marketplace_sync(marketplace.id, full=True)
    assert set(synced_plugins(db_session, marketplace.id)) == {"alpha"}
    assert send_task.call_count == 1
    task_kwargs = send_task.call_args.kwargs["kwargs"]
    assert task_kwargs["full"] is True
    assert sync.marketplace_syncing(marketplace.id)

    sync_marketplace_task.run(**task_kwargs)
    db_session.expire_all()
    assert set(synced_plugins(db_session, marketplace.id)) == {"alpha", "beta"}
    assert send_task.call_count == 1
    assert not sync.marketplace_syncing(marketplace.id)


def test_a_push_as_a_sync_ends_queues_one_full_sync(
    db_session: Session,
    users: tuple[User, User, User],
    marketplace_ids: list[Any],
    send_task: MagicMock,
) -> None:
    owner = users[0]
    marketplace = make_marketplace(
        db_session, marketplace_ids, login=owner, owner=owner
    )
    cache = get_cache_backend()
    real_getdel = cache.getdel

    def read_then_push(key: str) -> bytes | None:
        value = real_getdel(key)
        # The push lands just after the run read the push flag.
        sync.request_marketplace_sync_after_push(marketplace.id, BackgroundTasks())
        return value

    def applied(*_args: Any, **_kwargs: Any) -> MarketplaceSyncResult:
        return MarketplaceSyncResult(status=MarketplaceSyncStatus.APPLIED)

    with (
        patch.object(sync, "sync_marketplace", applied),
        patch.object(cache, "getdel", read_then_push),
        patch.object(sync, "get_cache_backend", return_value=cache),
    ):
        sync.run_marketplace_sync(marketplace.id, full=True)

    assert [call.kwargs["kwargs"]["full"] for call in send_task.call_args_list] == [
        True
    ]
    assert sync.marketplace_syncing(marketplace.id)


def test_a_push_while_a_sync_holds_the_lock_gets_a_full_sync(
    db_session: Session,
    users: tuple[User, User, User],
    marketplace_ids: list[Any],
    send_task: MagicMock,
) -> None:
    owner = users[0]
    marketplace = make_marketplace(
        db_session, marketplace_ids, login=owner, owner=owner
    )
    cache = get_cache_backend()
    running_key = f"marketplace_syncing:{marketplace.id}"
    real_delete = cache.delete

    def delete_then_push(key: str) -> None:
        real_delete(key)
        if key == running_key:
            # The push queues a task while this run still holds the lock, so
            # that task would find the lock held and quit.
            sync.request_marketplace_sync_after_push(marketplace.id, BackgroundTasks())

    def applied(*_args: Any, **_kwargs: Any) -> MarketplaceSyncResult:
        return MarketplaceSyncResult(status=MarketplaceSyncStatus.APPLIED)

    with (
        patch.object(sync, "sync_marketplace", applied),
        patch.object(cache, "delete", delete_then_push),
        patch.object(sync, "get_cache_backend", return_value=cache),
    ):
        sync.run_marketplace_sync(marketplace.id, full=True)

    assert [call.kwargs["kwargs"]["full"] for call in send_task.call_args_list] == [
        True,
        True,
    ]


def test_a_push_during_a_continued_sync_makes_the_next_run_full(
    db_session: Session,
    users: tuple[User, User, User],
    marketplace_ids: list[Any],
    send_task: MagicMock,
) -> None:
    owner = users[0]
    marketplace = make_marketplace(
        db_session, marketplace_ids, login=owner, owner=owner
    )

    def push_and_defer(*_args: Any, **_kwargs: Any) -> MarketplaceSyncResult:
        sync.request_marketplace_sync_after_push(marketplace.id, BackgroundTasks())
        return MarketplaceSyncResult(
            status=MarketplaceSyncStatus.APPLIED, more_to_store=True
        )

    with patch.object(sync, "sync_marketplace", push_and_defer):
        sync.run_marketplace_sync(marketplace.id, full=False)

    assert [call.kwargs["kwargs"]["full"] for call in send_task.call_args_list] == [
        True
    ]


def test_a_failed_sync_runs_no_push_rerun_and_does_not_block(
    db_session: Session,
    users: tuple[User, User, User],
    marketplace_ids: list[Any],
    send_task: MagicMock,
) -> None:
    owner = users[0]
    marketplace = make_marketplace(
        db_session, marketplace_ids, login=owner, owner=owner
    )

    def push_then_fail(*_args: Any, **_kwargs: Any) -> MarketplaceSyncResult:
        sync.request_marketplace_sync_after_push(marketplace.id, BackgroundTasks())
        raise RuntimeError("sync broke")

    with (
        patch.object(sync, "sync_marketplace", push_then_fail),
        pytest.raises(RuntimeError),
    ):
        sync.run_marketplace_sync(marketplace.id, full=True)

    send_task.assert_not_called()
    assert not sync.marketplace_syncing(marketplace.id)


def test_syncing_flag_lives_as_long_as_the_lock_lease(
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
    cache = get_cache_backend()
    ttls: list[int] = []

    def sync_and_read_ttl(
        marketplace_id: Any, _lock: CacheLock | None = None, **_kwargs: Any
    ) -> MarketplaceSyncResult:
        ttls.append(cache.ttl(f"marketplace_syncing:{marketplace_id}"))
        return MarketplaceSyncResult(status=MarketplaceSyncStatus.APPLIED)

    with patch.object(sync, "sync_marketplace", sync_and_read_ttl):
        sync.run_marketplace_sync(marketplace.id, full=True)
    assert len(ttls) == 1
    # A dead worker leaves the flag for minutes, not for the whole sync limit.
    assert 0 < ttls[0] <= 5 * 60


def test_sync_now_sends_one_task_until_it_runs(
    db_session: Session,
    users: tuple[User, User, User],
    marketplace_ids: list[Any],
    send_task: MagicMock,
) -> None:
    owner = users[0]
    marketplace = make_marketplace(
        db_session, marketplace_ids, login=owner, owner=owner
    )
    for _ in range(2):
        view = api.sync_marketplace_now(
            http_request(), marketplace.id, BackgroundTasks(), owner, db_session
        )
        assert view.syncing
    assert [call.args for call in send_task.call_args_list] == [
        (OnyxCeleryTask.SYNC_MARKETPLACE,)
    ]
    assert send_task.call_args.kwargs["kwargs"]["marketplace_id"] == str(marketplace.id)


def test_a_queued_sync_that_no_worker_takes_stops_blocking_soon(
    db_session: Session,
    users: tuple[User, User, User],
    marketplace_ids: list[Any],
    send_task: MagicMock,
) -> None:
    owner = users[0]
    marketplace = make_marketplace(
        db_session, marketplace_ids, login=owner, owner=owner
    )
    api.sync_marketplace_now(
        http_request(), marketplace.id, BackgroundTasks(), owner, db_session
    )
    assert send_task.call_count == 1
    queued_ttl = get_cache_backend().ttl(f"marketplace_sync_queued:{marketplace.id}")
    assert 0 < queued_ttl <= 5 * 60
    assert send_task.call_args.kwargs["expires"] == sync.SYNC_TASK_EXPIRES_SECONDS


def test_sync_now_after_a_failed_send_sends_again(
    db_session: Session,
    users: tuple[User, User, User],
    marketplace_ids: list[Any],
    send_task: MagicMock,
) -> None:
    owner = users[0]
    marketplace = make_marketplace(
        db_session, marketplace_ids, login=owner, owner=owner
    )
    send_task.side_effect = ConnectionError("broker down")
    with pytest.raises(ConnectionError):
        api.sync_marketplace_now(
            http_request(), marketplace.id, BackgroundTasks(), owner, db_session
        )
    assert not api.get_marketplace(
        http_request(), marketplace.id, owner, db_session
    ).syncing

    send_task.side_effect = None
    view = api.sync_marketplace_now(
        http_request(), marketplace.id, BackgroundTasks(), owner, db_session
    )
    assert view.syncing
    assert send_task.call_count == 2


def test_sync_that_lost_its_lock_writes_nothing(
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
    expired = get_cache_backend().lock(f"marketplace_sync:{marketplace.id}", timeout=60)

    sync.sync_marketplace(marketplace.id, expired, full=True)

    assert synced_plugins(db_session, marketplace.id) == {}
    assert reload(db_session, marketplace).last_synced_at is None
    assert existing_files(db_session, staged_file_ids) == set()


def test_a_running_sync_extends_its_lock_between_steps(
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
    lock = _hold_lock(marketplace.id)
    try:
        with patch.object(lock, "extend", wraps=lock.extend) as extend:
            sync.sync_marketplace(marketplace.id, lock, full=True)
    finally:
        lock.release()
    assert set(synced_plugins(db_session, marketplace.id)) == {"alpha"}
    assert extend.call_count >= 3
    assert {call.args for call in extend.call_args_list} == {
        (sync.SYNC_LOCK_TIMEOUT_SECONDS,)
    }


def test_a_sync_that_lost_its_lock_keeps_the_newer_syncing_key(
    db_session: Session,
    users: tuple[User, User, User],
    marketplace_ids: list[Any],
) -> None:
    owner = users[0]
    marketplace = make_marketplace(
        db_session, marketplace_ids, login=owner, owner=owner
    )
    newer: list[CacheLock] = []

    def lose_the_lock(
        marketplace_id: Any, lock: CacheLock | None = None, **_kwargs: Any
    ) -> MarketplaceSyncResult:
        assert lock is not None
        lock.release()
        newer.append(_hold_lock(marketplace_id))
        get_cache_backend().set(f"marketplace_syncing:{marketplace_id}", b"1", ex=60)
        return MarketplaceSyncResult(status=MarketplaceSyncStatus.FAILED)

    with patch.object(sync, "sync_marketplace", lose_the_lock):
        sync.run_marketplace_sync(marketplace.id, full=True)
    try:
        assert sync.marketplace_syncing(marketplace.id)
        assert newer[0].owned()
    finally:
        newer[0].release()


def test_a_failed_renewal_after_staging_deletes_the_staged_files(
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
    lock = _hold_lock(marketplace.id)

    def extend(_ttl: float) -> None:
        if staged_file_ids:
            raise ConnectionError("cache down")

    try:
        with (
            patch.object(lock, "extend", side_effect=extend),
            pytest.raises(ConnectionError),
        ):
            sync.sync_marketplace(marketplace.id, lock, full=True)
    finally:
        lock.release()
    assert staged_file_ids
    assert existing_files(db_session, staged_file_ids) == set()
    assert synced_plugins(db_session, marketplace.id) == {}


def test_deleted_marketplace_ends_the_task(
    db_session: Session,
    users: tuple[User, User, User],
    fake_github: FakeGitHub,  # noqa: ARG001
    connections: Connections,  # noqa: ARG001
    marketplace_ids: list[Any],
) -> None:
    owner = users[0]
    marketplace = make_marketplace(
        db_session, marketplace_ids, login=owner, owner=owner
    )
    marketplace_id = marketplace.id
    db_session.delete(marketplace)
    db_session.commit()
    sync.run_marketplace_sync(marketplace_id, full=True)
    _hold_lock(marketplace_id).release()


def test_failed_sync_records_the_error_and_frees_the_lock(
    db_session: Session,
    users: tuple[User, User, User],
    marketplace_ids: list[Any],
) -> None:
    owner = users[0]
    marketplace = make_marketplace(
        db_session, marketplace_ids, login=owner, owner=owner
    )

    def failing_sync(
        _marketplace_id: Any, _lock: CacheLock | None = None, **_kwargs: Any
    ) -> None:
        raise RuntimeError("boom")

    with (
        patch.object(sync, "sync_marketplace", failing_sync),
        pytest.raises(RuntimeError),
    ):
        sync.run_marketplace_sync(marketplace.id, full=True)
    assert reload(db_session, marketplace).last_error == sync.SYNC_FAILED_ERROR
    _hold_lock(marketplace.id).release()


def _limit_bytes(monkeypatch: pytest.MonkeyPatch, max_bytes: int) -> None:
    monkeypatch.setattr(
        sync,
        "SYNC_BUDGET",
        sync.SYNC_BUDGET.model_copy(update={"max_bytes": max_bytes}),
    )


def _tick_clock(monkeypatch: pytest.MonkeyPatch, seconds: float) -> None:
    """Each look at the read clock takes one second; the sync reads the same
    clock without moving it."""
    now = [0.0]

    def tick() -> float:
        now[0] += 1
        return now[0]

    monkeypatch.setattr(reader, "monotonic", tick)
    monkeypatch.setattr(sync, "monotonic", lambda: now[0])
    monkeypatch.setattr(
        sync, "SYNC_BUDGET", sync.SYNC_BUDGET.model_copy(update={"seconds": seconds})
    )


def _push_three_large_plugins(fake_github: FakeGitHub) -> None:
    files = plugin_files("alpha", "beta", "gamma")
    for name in ("alpha", "beta", "gamma"):
        files[f"plugins/{name}/skills/{name}/data.txt"] = b"x" * 10_000
    fake_github.push(OWNER, REPO, files)


def _push_mixed_catalog(fake_github: FakeGitHub, version: int) -> None:
    """Local and remote entries, large and small, blocked and not supported.
    Version 2 changes, adds and removes entries."""
    names = ["alpha", "beta", "gamma", "delta"] + (["epsilon"] if version == 2 else [])
    files = plugin_files(*names)
    for name in ("alpha", "gamma"):
        files[f"plugins/{name}/skills/{name}/data.txt"] = b"x" * 10_000
    if version == 2:
        files["plugins/beta/skills/beta/notes.md"] = b"changed" * 1_000
    remotes = ["one", "two"] if version == 1 else ["two", "three"]
    for repo in remotes:
        fake_github.push(
            "upstream",
            repo,
            {
                f"skills/{repo}/SKILL.md": skill_md(repo),
                f"skills/{repo}/data.txt": f"{repo} {version}".encode() * 2_000,
            },
        )
    entries: list[dict[str, JsonValue]] = [
        {"name": name, "source": f"./plugins/{name}"} for name in names
    ]
    entries += [
        {"name": repo, "source": {"source": "github", "repo": f"upstream/{repo}"}}
        for repo in remotes
    ]
    entries += [
        {"name": "missing", "source": "./plugins/missing"},
        {"name": "npm", "source": {"source": "npm", "package": "x"}},
        {"name": "gone", "source": {"source": "github", "repo": "upstream/gone"}},
    ]
    files[CLAUDE] = catalog_with(entries)
    fake_github.push(OWNER, REPO, files)


def _synced_state(
    db_session: Session, marketplace_id: Any
) -> tuple[dict[str, Any], list[Any]]:
    """Each plugin's current files, and the stored entry results."""
    plugins: dict[str, Any] = {}
    for name, plugin in synced_plugins(db_session, marketplace_id).items():
        version = db_session.get(PluginVersion, plugin.current_version_id)
        assert version is not None
        plugins[name] = version.file_manifest
    marketplace = db_session.get(Marketplace, marketplace_id)
    assert marketplace is not None
    return plugins, marketplace.last_sync_result or []


@pytest.mark.parametrize(
    "limit",
    [("bytes", 15_000), ("bytes", 25_000), ("seconds", 4), ("seconds", 8)],
    ids=lambda limit: f"{limit[0]}-{limit[1]}",
)
def test_a_chain_of_limited_syncs_ends_as_one_sync_without_limits(
    limit: tuple[str, int],
    db_session: Session,
    users: tuple[User, User, User],
    fake_github: FakeGitHub,
    connections: Connections,  # noqa: ARG001
    marketplace_ids: list[Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    unlimited = make_marketplace(
        db_session, marketplace_ids, login=users[0], owner=users[0]
    )
    limited = make_marketplace(
        db_session, marketplace_ids, login=users[1], owner=users[1]
    )
    _push_mixed_catalog(fake_github, 1)
    sync.sync_marketplace(unlimited.id, full=True)
    sync.sync_marketplace(limited.id, full=True)
    _push_mixed_catalog(fake_github, 2)
    sync.sync_marketplace(unlimited.id, full=True)

    kind, value = limit
    if kind == "bytes":
        _limit_bytes(monkeypatch, value)
    else:
        _tick_clock(monkeypatch, value)
        # A fetch batch is built in full, so one repository per batch lets
        # the time limit fall between remote entries.
        monkeypatch.setattr(reader, "REMOTE_REPOSITORY_FETCH_WORKERS", 1)
    monkeypatch.setattr(sync, "DISABLE_VECTOR_DB", True)
    runs: list[bool] = []
    real_sync = sync.sync_marketplace

    def recording_sync(
        marketplace_id: Any, lock: CacheLock | None = None, *, full: bool
    ) -> MarketplaceSyncResult:
        runs.append(full)
        return real_sync(marketplace_id, lock, full=full)

    monkeypatch.setattr(sync, "sync_marketplace", recording_sync)

    sync.run_marketplace_sync(limited.id, full=True)

    assert len(runs) > 1
    assert runs == [True] + [False] * (len(runs) - 1)
    assert _synced_state(db_session, limited.id) == _synced_state(
        db_session, unlimited.id
    )
    assert reload(db_session, limited).last_error is None
    assert not sync.marketplace_syncing(limited.id)


def test_a_user_sync_reads_a_remote_branch_that_moved(
    db_session: Session,
    users: tuple[User, User, User],
    fake_github: FakeGitHub,
    connections: Connections,  # noqa: ARG001
    marketplace_ids: list[Any],
    send_task: MagicMock,
) -> None:
    owner = users[0]
    fake_github.push(
        "upstream", "remote", {"skills/remote/SKILL.md": skill_md("remote")}
    )
    fake_github.push(
        OWNER,
        REPO,
        {
            CLAUDE: catalog_with(
                [
                    {
                        "name": "remote",
                        "source": {"source": "github", "repo": "upstream/remote"},
                    }
                ]
            )
        },
    )
    marketplace = make_marketplace(
        db_session, marketplace_ids, login=owner, owner=owner
    )
    sync.sync_marketplace(marketplace.id, full=True)
    first = synced_plugins(db_session, marketplace.id)["remote"].current_version_id
    # The remote's default branch moves; the marketplace commit does not.
    fake_github.push(
        "upstream",
        "remote",
        {"skills/remote/SKILL.md": skill_md("remote"), "skills/remote/new.md": b"new"},
    )

    # A continuation trusts the results stored for this marketplace commit.
    sync.sync_marketplace(marketplace.id, full=False)
    assert (
        synced_plugins(db_session, marketplace.id)["remote"].current_version_id == first
    )

    api.sync_marketplace_now(
        http_request(), marketplace.id, BackgroundTasks(), owner, db_session
    )
    sync_marketplace_task.run(**send_task.call_args.kwargs["kwargs"])

    assert send_task.call_args.kwargs["kwargs"]["full"] is True
    assert (
        synced_plugins(db_session, marketplace.id)["remote"].current_version_id != first
    )


def test_a_continuation_reads_again_an_entry_whose_plugin_is_gone(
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
    plugin = lock_plugin(
        synced_plugins(db_session, marketplace.id)["alpha"].id, db_session
    )
    assert plugin is not None
    file_ids = delete_skill(plugin, db_session)
    db_session.commit()
    delete_files_best_effort(file_ids, "test cleanup")

    result = sync.sync_marketplace(marketplace.id, full=False)

    assert result.status == MarketplaceSyncStatus.APPLIED
    assert len(result.created) == 1
    assert set(synced_plugins(db_session, marketplace.id)) == {"alpha", "beta"}
    assert reload(db_session, marketplace).last_error is None


@pytest.mark.parametrize("kind", ["bytes", "seconds"])
def test_a_sync_that_reads_no_entry_ends_the_chain(
    kind: str,
    db_session: Session,
    users: tuple[User, User, User],
    fake_github: FakeGitHub,
    connections: Connections,  # noqa: ARG001
    marketplace_ids: list[Any],
    send_task: MagicMock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner = users[0]
    _push_three_large_plugins(fake_github)
    marketplace = make_marketplace(
        db_session, marketplace_ids, login=owner, owner=owner
    )
    if kind == "bytes":
        _limit_bytes(monkeypatch, 100)
    else:
        _tick_clock(monkeypatch, 0)

    sync.run_marketplace_sync(marketplace.id, full=True)

    assert synced_plugins(db_session, marketplace.id) == {}
    # Each entry shows that the sync limit stopped it.
    assert [
        (item["key"], item["status"], item["reason_code"])
        for item in reload(db_session, marketplace).last_sync_result or []
    ] == [(name, "blocked", "sync_limit") for name in ("alpha", "beta", "gamma")]
    send_task.assert_not_called()
    assert not sync.marketplace_syncing(marketplace.id)


@pytest.mark.parametrize("remote", [False, True], ids=["local", "remote"])
def test_entries_past_the_budget_are_not_fetched_or_built(
    remote: bool,
    db_session: Session,
    users: tuple[User, User, User],
    fake_github: FakeGitHub,
    connections: Connections,  # noqa: ARG001
    marketplace_ids: list[Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner = users[0]
    names = ["one", "two", "three"]
    if remote:
        for name in names:
            fake_github.push(
                "upstream",
                name,
                {
                    f"skills/{name}/SKILL.md": skill_md(name),
                    f"skills/{name}/data.txt": b"x" * 10_000,
                },
            )
        fake_github.push(
            OWNER,
            REPO,
            {
                CLAUDE: catalog_with(
                    [
                        {
                            "name": name,
                            "source": {"source": "github", "repo": f"upstream/{name}"},
                        }
                        for name in names
                    ]
                )
            },
        )
    else:
        files = plugin_files(*names)
        for name in names:
            files[f"plugins/{name}/skills/{name}/data.txt"] = b"x" * 10_000
        fake_github.push(OWNER, REPO, files)
    marketplace = make_marketplace(
        db_session, marketplace_ids, login=owner, owner=owner
    )
    _limit_bytes(monkeypatch, 15_000)
    monkeypatch.setattr(reader, "REMOTE_REPOSITORY_FETCH_WORKERS", 1)
    fetched: list[str] = []
    built: list[str] = []
    real_fetch = reader._fetch_remote
    real_build = reader.build_entry_bundle

    def record_fetch(adapter: Any, source: Any) -> Any:
        fetched.append(source.repo)
        return real_fetch(adapter, source)

    def record_build(*args: Any, **kwargs: Any) -> Any:
        built.append(args[3])
        return real_build(*args, **kwargs)

    monkeypatch.setattr(reader, "_fetch_remote", record_fetch)
    monkeypatch.setattr(reader, "build_entry_bundle", record_build)

    assert sync.sync_marketplace(marketplace.id, full=True).more_to_store

    # two passes the limit, so three is neither fetched nor built.
    assert built == ["one", "two"]
    assert fetched == (["one", "two"] if remote else [])
    assert [
        (item["key"], item["reason_code"])
        for item in reload(db_session, marketplace).last_sync_result or []
    ] == [("one", None), ("two", "sync_limit"), ("three", "sync_limit")]


def test_onyx_lite_runs_the_next_syncs_in_the_same_task(
    db_session: Session,
    users: tuple[User, User, User],
    fake_github: FakeGitHub,
    connections: Connections,  # noqa: ARG001
    marketplace_ids: list[Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner = users[0]
    _push_three_large_plugins(fake_github)
    marketplace = make_marketplace(
        db_session, marketplace_ids, login=owner, owner=owner
    )
    _limit_bytes(monkeypatch, 15_000)
    monkeypatch.setattr(sync, "DISABLE_VECTOR_DB", True)
    syncing_between: list[bool] = []
    real_once = sync._sync_once

    def recording_once(*args: Any) -> bool:
        syncing_between.append(sync.marketplace_syncing(marketplace.id))
        return real_once(*args)

    monkeypatch.setattr(sync, "_sync_once", recording_once)

    sync.run_marketplace_sync(marketplace.id, full=True)

    assert set(synced_plugins(db_session, marketplace.id)) == {
        "alpha",
        "beta",
        "gamma",
    }
    assert syncing_between == [True, True, True]
    assert not sync.marketplace_syncing(marketplace.id)


def test_the_next_sync_is_queued_before_the_lock_is_released(
    db_session: Session,
    users: tuple[User, User, User],
    fake_github: FakeGitHub,
    connections: Connections,  # noqa: ARG001
    marketplace_ids: list[Any],
    send_task: MagicMock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner = users[0]
    _push_three_large_plugins(fake_github)
    marketplace = make_marketplace(
        db_session, marketplace_ids, login=owner, owner=owner
    )
    _limit_bytes(monkeypatch, 15_000)
    syncing_at_send: list[bool] = []
    send_task.side_effect = lambda *_args, **_kwargs: syncing_at_send.append(
        sync.marketplace_syncing(marketplace.id)
    )

    sync.run_marketplace_sync(marketplace.id, full=True)
    for queued in range(2):
        assert send_task.call_count == queued + 1
        sync_marketplace_task.run(**send_task.call_args_list[queued].kwargs["kwargs"])

    assert send_task.call_count == 2
    assert [call.kwargs["kwargs"]["full"] for call in send_task.call_args_list] == [
        False,
        False,
    ]
    assert send_task.call_args.kwargs["expires"] == sync.SYNC_TASK_EXPIRES_SECONDS
    assert syncing_at_send == [True, True]
    assert len(synced_plugins(db_session, marketplace.id)) == 3
    assert not sync.marketplace_syncing(marketplace.id)


def test_a_sync_that_lost_its_lock_queues_no_next_sync(
    db_session: Session,
    users: tuple[User, User, User],
    marketplace_ids: list[Any],
    send_task: MagicMock,
) -> None:
    owner = users[0]
    marketplace = make_marketplace(
        db_session, marketplace_ids, login=owner, owner=owner
    )

    def lose_the_lock(
        _marketplace_id: Any, lock: CacheLock | None = None, **_kwargs: Any
    ) -> MarketplaceSyncResult:
        assert lock is not None
        lock.release()
        return MarketplaceSyncResult(
            status=MarketplaceSyncStatus.APPLIED, more_to_store=True
        )

    with patch.object(sync, "sync_marketplace", lose_the_lock):
        sync.run_marketplace_sync(marketplace.id, full=True)

    send_task.assert_not_called()
    assert not get_cache_backend().exists(f"marketplace_sync_queued:{marketplace.id}")


def test_a_failed_send_of_the_next_sync_records_an_error(
    db_session: Session,
    users: tuple[User, User, User],
    fake_github: FakeGitHub,
    connections: Connections,  # noqa: ARG001
    marketplace_ids: list[Any],
    send_task: MagicMock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner = users[0]
    _push_three_large_plugins(fake_github)
    marketplace = make_marketplace(
        db_session, marketplace_ids, login=owner, owner=owner
    )
    _limit_bytes(monkeypatch, 15_000)
    send_task.side_effect = ConnectionError("broker down")

    with pytest.raises(ConnectionError):
        sync.run_marketplace_sync(marketplace.id, full=True)

    assert len(synced_plugins(db_session, marketplace.id)) == 1
    assert reload(db_session, marketplace).last_error == sync.SYNC_CONTINUE_FAILED_ERROR
    assert not sync.marketplace_syncing(marketplace.id)


def test_a_lock_lost_during_the_apply_commits_nothing(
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
    lock = _hold_lock(marketplace.id)
    real_apply = sync.apply_marketplace_sync__no_commit

    def apply_past_the_lease(**kwargs: Any) -> MarketplaceSyncResult:
        result = real_apply(**kwargs)
        lock.release()
        return result

    try:
        with patch.object(
            sync, "apply_marketplace_sync__no_commit", apply_past_the_lease
        ):
            result = sync.sync_marketplace(marketplace.id, lock, full=True)
    finally:
        if lock.owned():
            lock.release()

    assert result.status == MarketplaceSyncStatus.FAILED
    assert synced_plugins(db_session, marketplace.id) == {}
    assert reload(db_session, marketplace).last_synced_at is None
    assert staged_file_ids
    assert existing_files(db_session, staged_file_ids) == set()
