"""An agent that Onyx can call needs a description. A save that clears the
description without the delegation setting, as Terraform sends it, turns
delegation off; a save that asks for delegation without one fails."""

from uuid import uuid4

import pytest
from sqlalchemy.orm import Session

from onyx.db.persona import upsert_persona
from tests.external_dependency_unit.conftest import create_test_user


def test_clearing_the_description_without_the_setting_turns_delegation_off(
    db_session: Session,
) -> None:
    user = create_test_user(db_session, "delegation_description_owner")
    persona = upsert_persona(
        user=user,
        name=f"delegation {uuid4().hex[:8]}",
        description="Answers from the handbook.",
        starter_messages=None,
        system_prompt=None,
        task_prompt=None,
        datetime_aware=None,
        is_public=False,
        tool_ids=[],
        allow_delegation=True,
        db_session=db_session,
    )
    assert persona.allow_delegation

    updated = upsert_persona(
        user=user,
        name=persona.name,
        description="",
        starter_messages=None,
        system_prompt=None,
        task_prompt=None,
        datetime_aware=None,
        is_public=False,
        tool_ids=[],
        persona_id=persona.id,
        db_session=db_session,
    )

    assert updated.description == ""
    assert not updated.allow_delegation


def test_asking_for_delegation_without_a_description_fails(
    db_session: Session,
) -> None:
    user = create_test_user(db_session, "delegation_description_asker")
    with pytest.raises(ValueError, match="needs a description"):
        upsert_persona(
            user=user,
            name=f"delegation {uuid4().hex[:8]}",
            description=" ",
            starter_messages=None,
            system_prompt=None,
            task_prompt=None,
            datetime_aware=None,
            is_public=False,
            tool_ids=[],
            allow_delegation=True,
            db_session=db_session,
        )
