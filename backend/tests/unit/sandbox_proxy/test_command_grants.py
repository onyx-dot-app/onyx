"""The foreground mark and the "approve for this command" grants of a chat
VM command (`sandbox_proxy/approval_cache.py`)."""

from uuid import UUID, uuid4

import pytest
from redis.exceptions import RedisError

from onyx.cache.interface import CacheBackend
from onyx.db.enums import ActionPolicy
from onyx.external_apps.matching.engine import MatchedAction
from onyx.sandbox_proxy import approval_cache
from onyx.server.features.sandbox import daemon_harness
from onyx.server.features.sandbox.firecracker.models import ExecSessionRecord
from tests.unit.fakes import FakeCache


def _action(
    action_type: str, policy: ActionPolicy, action_id: int | None = None
) -> MatchedAction:
    return MatchedAction(
        action_type=action_type,
        display_name=action_type,
        description="",
        policy=policy,
        action_id=action_id,
    )


def test_a_grant_covers_its_actions_of_its_integration_and_chat_only() -> None:
    cache = FakeCache()
    command, other_command = uuid4(), uuid4()
    chat, other_chat = uuid4(), uuid4()

    approval_cache.grant_command_actions(command, chat, 7, ["issues.create"], cache)

    def covers(
        command_id: UUID, chat_id: UUID, integration: int, actions: list[str]
    ) -> bool:
        return approval_cache.command_grants_cover(
            command_id, chat_id, integration, actions, cache
        )

    assert covers(command, chat, 7, ["issues.create"])
    assert not covers(command, chat, 7, ["issues.create", "issues.delete"])
    assert not covers(command, chat, 8, ["issues.create"])
    assert not covers(other_command, chat, 7, ["issues.create"])
    assert not covers(command, other_chat, 7, ["issues.create"])
    assert not covers(command, chat, 7, [])


def test_dropping_the_grants_of_a_command_keeps_other_commands() -> None:
    cache = FakeCache()
    command, other_command, chat = uuid4(), uuid4(), uuid4()
    approval_cache.grant_command_actions(command, chat, 7, ["issues.create"], cache)
    approval_cache.grant_command_actions(
        other_command, chat, 7, ["issues.create"], cache
    )

    approval_cache.drop_command_grants(command, cache)

    assert not approval_cache.command_grants_cover(
        command, chat, 7, ["issues.create"], cache
    )
    assert approval_cache.command_grants_cover(
        other_command, chat, 7, ["issues.create"], cache
    )


def test_a_grant_does_not_cover_once_its_command_is_marked_ended(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A request between the ended mark and the delete gets no grant."""
    cache = FakeCache()
    command, chat = uuid4(), uuid4()
    approval_cache.grant_command_actions(command, chat, 7, ["issues.create"], cache)
    monkeypatch.setattr(cache, "delete_prefix", lambda _prefix: None)

    approval_cache.drop_command_grants(command, cache)

    assert not approval_cache.command_grants_cover(
        command, chat, 7, ["issues.create"], cache
    )


def test_dropping_a_command_without_grants_scans_no_keys(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cache = FakeCache()
    scanned: list[str] = []
    delete_prefix = cache.delete_prefix

    def scan(prefix: str) -> None:
        scanned.append(prefix)
        delete_prefix(prefix)

    monkeypatch.setattr(cache, "delete_prefix", scan)
    command, chat = uuid4(), uuid4()

    approval_cache.drop_command_grants(command, cache)
    assert scanned == []

    granted = uuid4()
    approval_cache.grant_command_actions(granted, chat, 7, ["issues.create"], cache)
    approval_cache.drop_command_grants(granted, cache)
    assert len(scanned) == 1
    assert not approval_cache.command_grants_cover(
        granted, chat, 7, ["issues.create"], cache
    )


def test_a_grant_covers_ask_actions_and_never_one_that_always_asks() -> None:
    assert approval_cache.command_grant_actions(
        [
            _action("issues.create", ActionPolicy.ASK, action_id=3),
            _action("issues.list", ActionPolicy.ALWAYS, action_id=4),
            _action("issues.close", ActionPolicy.ASK),
        ]
    ) == ["id:3", "key:issues.close"]
    assert (
        approval_cache.command_grant_actions(
            [
                _action("issues.create", ActionPolicy.ASK),
                _action("unspecified", ActionPolicy.ASK),
            ]
        )
        == []
    )


def test_the_foreground_mark_names_the_chat() -> None:
    cache = FakeCache()
    command, chat, other_chat = uuid4(), uuid4(), uuid4()
    assert not approval_cache.command_in_foreground(command, chat, cache)

    approval_cache.mark_command_foreground(command, chat, cache)

    assert approval_cache.command_in_foreground(command, chat, cache)
    assert not approval_cache.command_in_foreground(command, other_chat, cache)
    approval_cache.clear_command_foreground(command, cache)
    assert not approval_cache.command_in_foreground(command, chat, cache)


def test_a_failed_grant_drop_still_ends_the_command(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The command's result and the cleanup of other commands do not wait on
    the grant drop; the grants then end with their TTL."""
    removed: list[str] = []
    dropped: list[tuple[UUID, CacheBackend]] = []

    def drop(command_id: UUID, cache: CacheBackend) -> None:
        dropped.append((command_id, cache))
        raise RedisError("down")

    monkeypatch.setattr(
        daemon_harness,
        "remove_exec_session",
        lambda _cache, _sandbox, exec_session_id: removed.append(exec_session_id),
    )
    monkeypatch.setattr(daemon_harness.approval_cache, "drop_command_grants", drop)
    record = ExecSessionRecord(
        exec_session_id="exec-1",
        chat_session_id=str(uuid4()),
        execution_id="execution-1",
        command_id=uuid4(),
        attempt=0,
        generation=0,
        last_used=0.0,
    )

    cache = FakeCache()
    daemon_harness._end_exec_session(cache, uuid4(), record)

    assert dropped == [(record.command_id, cache)]
    assert removed == ["exec-1"]


def test_a_failed_record_drop_still_ends_the_grants(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The proxy checks the grants, not the record, so they end first."""
    dropped: list[UUID] = []

    def remove(_cache: CacheBackend, _sandbox: UUID, _exec_session_id: str) -> None:
        raise RedisError("down")

    monkeypatch.setattr(daemon_harness, "remove_exec_session", remove)
    monkeypatch.setattr(
        daemon_harness.approval_cache,
        "drop_command_grants",
        lambda command_id, _cache: dropped.append(command_id),
    )
    record = ExecSessionRecord(
        exec_session_id="exec-1",
        chat_session_id=str(uuid4()),
        execution_id="execution-1",
        command_id=uuid4(),
        attempt=0,
        generation=0,
        last_used=0.0,
    )

    with pytest.raises(RedisError):
        daemon_harness._end_exec_session(FakeCache(), uuid4(), record)

    assert dropped == [record.command_id]
