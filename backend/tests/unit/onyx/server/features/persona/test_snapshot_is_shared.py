"""`MinimalPersonaSnapshot.is_shared` shows a user or group share to the
owner and editors only, also for an owner group."""

from unittest.mock import MagicMock

import pytest

from onyx.db.enums import PersonaAccessLevel
from onyx.server.features.persona.models import MinimalPersonaSnapshot
from tests.unit.onyx.server.features.persona.test_knowledge_sources import (
    _make_persona,
)


@pytest.mark.parametrize(
    ("level", "user_shares", "group_shares", "owner_group_id", "expected"),
    [
        (PersonaAccessLevel.OWNER, [MagicMock()], [], None, True),
        (PersonaAccessLevel.EDITOR, [], [MagicMock()], None, True),
        # A group owns it: the group's members have it.
        (PersonaAccessLevel.EDITOR, [], [], 3, True),
        (PersonaAccessLevel.OWNER, [], [], None, False),
        (PersonaAccessLevel.VIEWER, [MagicMock()], [], None, None),
        (None, [MagicMock()], [], None, None),
    ],
)
def test_is_shared_is_for_the_owner_and_editors(
    level: PersonaAccessLevel | None,
    user_shares: list[MagicMock],
    group_shares: list[MagicMock],
    owner_group_id: int | None,
    expected: bool | None,
) -> None:
    persona = _make_persona(
        is_public=False, user_shares=user_shares, group_shares=group_shares
    )
    persona.owner_group_id = owner_group_id
    snapshot = MinimalPersonaSnapshot.from_model(persona, user_permission=level)
    assert snapshot.is_shared is expected
