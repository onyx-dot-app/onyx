"""Under OPEN publishing, a version of a plugin with hooks still waits for an
admin's review: a hook runs any file of its plugin in each user's sandbox."""

from typing import Any
from unittest.mock import MagicMock
from uuid import UUID, uuid4

import pytest

import onyx.db.plugin as plugin_db
from onyx.db.enums import MarketplaceKind, PluginPublishingPolicy, PluginReviewStatus
from onyx.db.models import PluginReviewRequest
from onyx.server.settings.models import Settings
from onyx.skills.models import PluginHook

_HOOK = PluginHook(event="PreToolUse", type="command", command="check.sh")
_SKIPPED = PluginHook(
    event="Notification",
    type="command",
    command="notify.sh",
    unsupported_reason="Onyx does not run Notification hooks yet.",
)


def _publish(
    monkeypatch: pytest.MonkeyPatch,
    hooks: dict[UUID, list[PluginHook]],
    version_id: UUID,
    published_version_id: UUID | None,
) -> MagicMock:
    monkeypatch.setattr(
        plugin_db,
        "load_settings",
        lambda raise_on_error=False: Settings(  # noqa: ARG005
            plugin_publishing=PluginPublishingPolicy.OPEN
        ),
    )
    monkeypatch.setattr(
        plugin_db,
        "has_global_permission",
        lambda user, permission: False,  # noqa: ARG005
    )
    monkeypatch.setattr(
        plugin_db,
        "get_versions_hooks",
        lambda ids, db_session: {  # noqa: ARG005
            version: hooks[version] for version in ids if version in hooks
        },
    )
    published: list[Any] = []
    monkeypatch.setattr(
        plugin_db,
        "publish_plugin__no_commit",
        lambda plugin_id, on_clash, db_session: published.append(plugin_id),  # noqa: ARG005
    )
    plugin = MagicMock(
        marketplace=MagicMock(kind=MarketplaceKind.USER_UPLOADS),
        published_version_id=published_version_id,
    )
    db_session = MagicMock()
    plugin_db.publish_or_request_review__no_commit(
        plugin, version_id, MagicMock(), db_session
    )
    plugin.published_now = bool(published)
    plugin.requested = [
        call.args[0].version_id
        for call in db_session.add.call_args_list
        if isinstance(call.args[0], PluginReviewRequest)
        and call.args[0].status == PluginReviewStatus.PENDING
    ]
    return plugin


def test_a_version_with_hooks_waits_for_review(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    version = uuid4()
    plugin = _publish(monkeypatch, {version: [_HOOK]}, version, None)
    assert plugin.requested == [version]
    assert not plugin.published_now


def test_a_version_that_drops_the_published_hooks_waits_for_review(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    published, version = uuid4(), uuid4()
    plugin = _publish(monkeypatch, {published: [_HOOK]}, version, published)
    assert plugin.requested == [version]


@pytest.mark.parametrize("hooks", [[], [_SKIPPED]])
def test_a_version_without_hooks_that_run_publishes(
    monkeypatch: pytest.MonkeyPatch, hooks: list[PluginHook]
) -> None:
    version = uuid4()
    plugin = _publish(monkeypatch, {version: hooks}, version, None)
    assert plugin.published_now
    assert plugin.published_version_id == version
    assert plugin.requested == []
