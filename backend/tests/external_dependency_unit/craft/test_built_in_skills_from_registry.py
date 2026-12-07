"""A built-in skill comes from the code registry (``BUILT_IN_SKILLS``) and has
no ``skill`` row: its id is derived, and the listings, the fetch by id and the
run-time list read the registry and its availability."""

from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from onyx.db.models import Skill, User
from onyx.db.skill import (
    fetch_editable_skill,
    fetch_skill,
    list_runtime_skills_for_user,
    list_skills,
)
from onyx.skills.built_in import (
    BUILT_IN_SKILLS,
    EXTERNAL_APP_SKILL_ID_TO_APP_TYPE,
    BuiltInSkillDefinition,
)
from tests.external_dependency_unit.craft.db_helpers import make_skill

_PPTX = BUILT_IN_SKILLS["pptx"]


def _listed(user: User, db_session: Session) -> set[str]:
    return {
        skill.built_in_skill_id
        for skill in list_skills(user=user, db_session=db_session)
        if isinstance(skill, BuiltInSkillDefinition)
    }


def _gate_pptx(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(
        BUILT_IN_SKILLS,
        _PPTX.built_in_skill_id,
        BuiltInSkillDefinition(
            built_in_skill_id=_PPTX.built_in_skill_id,
            is_available=lambda _: False,
            unavailable_reason="dependency missing in test",
        ),
    )


def test_a_built_in_is_listed_fetched_and_run_with_no_row(
    db_session: Session, test_user: User
) -> None:
    assert db_session.scalar(select(Skill.id).where(Skill.id == _PPTX.id)) is None

    assert _PPTX.built_in_skill_id in _listed(test_user, db_session)
    assert fetch_skill(_PPTX.id, user=test_user, db_session=db_session) is _PPTX
    assert _PPTX.id in {
        skill.id
        for skill in list_runtime_skills_for_user(user=test_user, db_session=db_session)
    }


def test_every_available_built_in_is_listed(
    db_session: Session, test_user: User
) -> None:
    # An app built-in shows only to a user who has an integration of its app.
    available = {
        built_in_skill_id
        for built_in_skill_id, definition in BUILT_IN_SKILLS.items()
        if definition.is_available(db_session)
        and built_in_skill_id not in EXTERNAL_APP_SKILL_ID_TO_APP_TYPE
    }

    assert available <= _listed(test_user, db_session)


def test_an_unavailable_built_in_is_not_listed_or_fetched(
    db_session: Session, test_user: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    _gate_pptx(monkeypatch)

    assert _PPTX.built_in_skill_id not in _listed(test_user, db_session)
    assert fetch_skill(_PPTX.id, user=test_user, db_session=db_session) is None


def test_the_browser_built_in_follows_enable_browser(
    db_session: Session, test_user: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    def runtime() -> set[str | None]:
        return {
            skill.built_in_skill_id
            for skill in list_runtime_skills_for_user(
                user=test_user, db_session=db_session
            )
        }

    monkeypatch.setattr("onyx.skills.built_in.ENABLE_BROWSER", False)
    assert "browser" not in runtime()

    monkeypatch.setattr("onyx.skills.built_in.ENABLE_BROWSER", True)
    assert "browser" in runtime()


def test_an_id_that_no_built_in_has_is_not_found(
    db_session: Session, test_user: User
) -> None:
    """The id of a row of an earlier release is such an id."""
    assert fetch_skill(uuid4(), user=test_user, db_session=db_session) is None


def test_a_built_in_is_not_editable(db_session: Session, test_user: User) -> None:
    assert fetch_editable_skill(_PPTX.id, user=test_user, db_session=db_session) is None

    custom = make_skill(
        db_session, name=f"custom-{uuid4().hex[:8]}", author_user_id=test_user.id
    )
    db_session.commit()
    editable = fetch_editable_skill(custom.id, user=test_user, db_session=db_session)
    assert editable is not None and editable.id == custom.id


def test_each_built_in_has_its_source_directory() -> None:
    for definition in BUILT_IN_SKILLS.values():
        assert isinstance(definition.source_dir, Path)
        assert definition.source_dir.is_dir()
