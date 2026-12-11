"""The hooks a share recipient runs stay at the version they turned on.

Each test rolls its transaction back."""

from __future__ import annotations

from collections.abc import Callable
from uuid import uuid4

import pytest
from sqlalchemy.orm import Session

from onyx.db import skill as skill_db
from onyx.db.enums import PluginHooksPolicy, SkillSharePermission
from onyx.db.models import Plugin, PluginVersion, User
from onyx.db.skill import set_skill_enabled_for_user, skill_user_states
from onyx.server.settings.models import Settings
from onyx.skills import hook_runtime
from tests.external_dependency_unit.craft.db_helpers import (
    make_skill,
    make_user,
    share_plugin_with_user,
)


def _settings(policy: PluginHooksPolicy) -> Callable[..., Settings]:
    return lambda raise_on_error=False: Settings(  # noqa: ARG005
        plugin_hooks=policy
    )


def _hook(command: str) -> dict[str, str]:
    return {"event": "PreToolUse", "type": "command", "command": command}


def _upload_version(db_session: Session, plugin: Plugin, command: str) -> None:
    version = PluginVersion(
        id=uuid4(),
        plugin_id=plugin.id,
        version_number=2,
        bundle_file_id=f"bundle-{uuid4().hex[:8]}",
        bundle_sha256="1" * 64,
        is_valid=True,
        hooks=[_hook(command)],
    )
    db_session.add(version)
    db_session.flush()
    plugin.current_version_id = version.id
    db_session.flush()


def _commands(user: User, db_session: Session) -> list[str | None]:
    db_session.expire_all()
    return [
        active.hook.command
        for active in hook_runtime.active_plugin_hooks(user.id, db_session)
    ]


def _paused(user: User, plugin: Plugin, db_session: Session) -> bool:
    return skill_user_states(user, [plugin.id], db_session)[plugin.id].hooks_paused


def test_a_share_recipient_runs_new_hooks_only_after_turning_the_plugin_on(
    db_session: Session,
    test_user: User,  # noqa: ARG001
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for module in (hook_runtime, skill_db):
        monkeypatch.setattr(module, "load_settings", _settings(PluginHooksPolicy.ALL))
    author = make_user(db_session, standard_account=True)
    recipient = make_user(db_session, standard_account=True)
    plugin = make_skill(db_session, author_user_id=author.id)
    first = db_session.get(PluginVersion, plugin.current_version_id)
    assert first is not None
    first.hooks = [_hook("old")]
    db_session.flush()
    share_plugin_with_user(
        db_session, plugin.id, recipient.id, SkillSharePermission.VIEWER
    )
    set_skill_enabled_for_user(
        skill_id=plugin.id, enabled=True, user=recipient, db_session=db_session
    )
    set_skill_enabled_for_user(
        skill_id=plugin.id, enabled=True, user=author, db_session=db_session
    )
    assert _commands(recipient, db_session) == ["old"]
    assert not _paused(recipient, plugin, db_session)

    _upload_version(db_session, plugin, "new")

    assert _commands(author, db_session) == ["new"]
    assert _commands(recipient, db_session) == []
    assert _paused(recipient, plugin, db_session)
    assert not _paused(author, plugin, db_session)
    with monkeypatch.context() as hooks_off:
        hooks_off.setattr(skill_db, "load_settings", _settings(PluginHooksPolicy.OFF))
        assert not _paused(recipient, plugin, db_session)

    set_skill_enabled_for_user(
        skill_id=plugin.id, enabled=False, user=recipient, db_session=db_session
    )
    set_skill_enabled_for_user(
        skill_id=plugin.id, enabled=True, user=recipient, db_session=db_session
    )
    assert _commands(recipient, db_session) == ["new"]
    assert not _paused(recipient, plugin, db_session)
