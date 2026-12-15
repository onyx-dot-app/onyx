"""Tests for ``BuiltInSkillDefinition`` construction-time validation."""

from __future__ import annotations

from unittest.mock import Mock
from uuid import UUID

import pytest
from pydantic import ValidationError
from sqlalchemy.orm import Session

from onyx.db.enums import MarketplaceKind
from onyx.server.features.skill.models import SkillMarketplace, SkillResponse
from onyx.server.settings.models import Settings
from onyx.skills.built_in import (
    BUILT_IN_SKILLS,
    DEEP_RESEARCH_SKILL_ID,
    ONYX_MARKETPLACE_ID,
    BuiltInSkillDefinition,
)


def _definition(name: str) -> BuiltInSkillDefinition:
    return BuiltInSkillDefinition(built_in_skill_id=name)


def test_valid_built_in_skill_id_constructs_cleanly() -> None:
    assert _definition("pptx").built_in_skill_id == "pptx"
    assert _definition("google-calendar").built_in_skill_id == "google-calendar"
    assert _definition("a").built_in_skill_id == "a"
    assert _definition("1-report").built_in_skill_id == "1-report"


@pytest.mark.parametrize(
    "bad",
    [
        "Pptx",  # uppercase
        "pptx skill",  # whitespace
        "-leading-dash",
        "trailing_underscore_",
        "has.dot",
        "x" * 65,  # too long
        "",
    ],
)
def test_invalid_built_in_skill_id_raises_at_construction(bad: str) -> None:
    with pytest.raises(ValidationError):
        _definition(bad)


def test_a_built_in_id_never_changes() -> None:
    """Saved chats hold the id, so a new namespace or name must fail here."""
    assert BUILT_IN_SKILLS["pptx"].id == UUID("3d741a49-8871-5aba-9b04-ba53866ad91d")
    ids = [definition.id for definition in BUILT_IN_SKILLS.values()]
    assert len(set(ids)) == len(ids)


def test_a_built_in_is_in_the_onyx_marketplace(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The web filters and groups by this id, so it must not change either."""
    monkeypatch.setattr(
        "onyx.skills.built_in.load_settings", lambda **_kwargs: Settings()
    )
    assert ONYX_MARKETPLACE_ID == UUID("b865b298-7e12-5969-a11e-d0388deb03c4")
    assert ONYX_MARKETPLACE_ID not in {
        definition.id for definition in BUILT_IN_SKILLS.values()
    }
    # A one-skill built-in and one in the plugin layout.
    for skill_id in ("pptx", DEEP_RESEARCH_SKILL_ID):
        response = SkillResponse.from_builtin(
            BUILT_IN_SKILLS[skill_id],
            Mock(spec=Session),
            enabled=True,
            can_toggle=False,
        )
        assert response.marketplace == SkillMarketplace(
            id=ONYX_MARKETPLACE_ID,
            name="Onyx",
            kind=MarketplaceKind.ONYX,
            repository=None,
            personal=False,
        )
