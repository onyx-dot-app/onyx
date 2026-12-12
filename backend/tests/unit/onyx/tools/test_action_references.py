"""How chat tool options and approval scopes name an integration action:
by its id, or by the deprecated name form that the request boundary turns
into the id."""

from typing import Any

import pytest
from pydantic import ValidationError

from onyx.tools.models import (
    ActionPreference,
    IntegrationEntry,
    ToolApprovalScope,
    ToolOptions,
)


@pytest.mark.parametrize(
    "fields",
    [
        {"action_id": 5},
        {"action_id": 5, "integration_id": 2},
        {"integration_id": 2, "action": "send"},
    ],
)
def test_a_preferred_action_takes_an_id_or_the_name_form(
    fields: dict[str, Any],
) -> None:
    assert (
        ActionPreference.model_validate(fields).model_dump(
            exclude={"type"}, exclude_none=True
        )
        == fields
    )


@pytest.mark.parametrize(
    "fields",
    [
        {},
        {"integration_id": 2},
        {"action": "send"},
        {"action_id": 5, "integration_id": 2, "action": "send"},
    ],
)
def test_a_preferred_action_names_exactly_one_action(fields: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        ActionPreference.model_validate(fields)


@pytest.mark.parametrize(
    "fields",
    [
        {"integration_id": 1, "integration_action_id": 2},
        {"builtin_action": "onyx:memory.remove"},
    ],
)
def test_an_approval_scope_names_an_integration_action_or_a_builtin_one(
    fields: dict[str, Any],
) -> None:
    ToolApprovalScope.model_validate(fields)


@pytest.mark.parametrize(
    "fields",
    [
        {},
        {"integration_id": 1},
        {"integration_action_id": 2},
        {"builtin_action": "memory.remove"},
        {"builtin_action": "onyx:memory.remove", "integration_id": 1},
    ],
)
def test_an_approval_scope_refuses_an_incomplete_or_mixed_action(
    fields: dict[str, Any],
) -> None:
    with pytest.raises(ValidationError):
        ToolApprovalScope.model_validate(fields)


def test_allowed_integrations_join_the_action_ids_of_each_integration() -> None:
    options = ToolOptions(
        allowed=[
            IntegrationEntry(integration_id=1, action_ids=[2]),
            IntegrationEntry(integration_id=1, action_ids=[3]),
            IntegrationEntry(integration_id=4),
            IntegrationEntry(integration_id=4, action_ids=[5]),
        ]
    )
    assert options.allowed_integrations() == {1: frozenset({2, 3}), 4: None}


def test_allowed_integrations_refuse_action_names_that_were_not_resolved() -> None:
    options = ToolOptions(
        allowed=[IntegrationEntry(integration_id=1, actions=["send"])]
    )
    with pytest.raises(RuntimeError):
        options.allowed_integrations()
