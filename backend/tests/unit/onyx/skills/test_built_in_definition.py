"""Tests for ``BuiltInSkillDefinition`` construction-time validation."""

from __future__ import annotations

from uuid import UUID

import pytest
from pydantic import ValidationError

from onyx.skills.built_in import BUILT_IN_SKILLS, BuiltInSkillDefinition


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
