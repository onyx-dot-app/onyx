"""A Publishing setting that cannot be read stops a publish, instead of
falling back to the OPEN default."""

from unittest.mock import MagicMock
from uuid import uuid4

import pytest

import onyx.db.skill as skill_db
import onyx.server.features.skill.response_helpers as response_helpers
from onyx.db.enums import MarketplaceKind
from onyx.server.settings.models import Settings


def test_publish_fails_closed_when_settings_read_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _load_settings(raise_on_error: bool = False) -> Settings:
        if raise_on_error:
            raise RuntimeError("kv down")
        return Settings()

    monkeypatch.setattr(skill_db, "load_settings", _load_settings)
    monkeypatch.setattr(
        skill_db,
        "ensure_can_edit_org_visibility",
        lambda plugin, user: None,  # noqa: ARG005
    )
    monkeypatch.setattr(
        skill_db,
        "check_base_version",
        lambda plugin, base: None,  # noqa: ARG005
    )
    monkeypatch.setattr(
        skill_db,
        "get_versions_hooks",
        lambda ids, db_session: {},  # noqa: ARG005
    )
    db_session = MagicMock()

    with pytest.raises(RuntimeError):
        skill_db.publish_skill__no_commit(
            MagicMock(
                marketplace=MagicMock(kind=MarketplaceKind.USER_UPLOADS),
                current_version_id=uuid4(),
                published_version_id=None,
            ),
            None,
            MagicMock(),
            db_session,
        )
    db_session.add.assert_not_called()
    db_session.flush.assert_not_called()


def test_skill_list_fails_closed_when_settings_read_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _load_settings(raise_on_error: bool = False) -> Settings:
        if raise_on_error:
            raise RuntimeError("kv down")
        return Settings()

    monkeypatch.setattr(response_helpers, "load_settings", _load_settings)

    with pytest.raises(RuntimeError):
        response_helpers.skills_list_response_for_user([], MagicMock(), MagicMock())
