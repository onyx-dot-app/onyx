import pytest
from pydantic import ValidationError

from onyx.db.enums import ActionPolicy, IntegrationKind
from onyx.sandbox_proxy.matching import (
    AllMatchedActions,
    GatedTarget,
    MatchedAction,
    actions_requiring_approval,
)


def _action(action_type: str, policy: ActionPolicy) -> MatchedAction:
    return MatchedAction(
        action_type=action_type,
        display_name=action_type,
        description="description",
        policy=policy,
    )


def test_rejects_empty_actions() -> None:
    with pytest.raises(ValidationError, match="actions must be non-empty"):
        AllMatchedActions(
            actions=(),
            target=GatedTarget(
                integration_id=1, kind=IntegrationKind.API, app_name="X"
            ),
        )


def test_actions_requiring_approval_from_live_matched_actions() -> None:
    actions = [
        _action("issues.create", ActionPolicy.ASK),
        _action("issues.read", ActionPolicy.ALWAYS),
        _action("issues.create", ActionPolicy.ASK),
    ]

    assert actions_requiring_approval(actions) == ["issues.create"]


def test_actions_requiring_approval_from_persisted_action_dicts() -> None:
    actions = [
        {"action_type": "files.upload", "policy": "ASK"},
        {"action_type": "issues.read", "policy": "ALWAYS"},
        {"action_type": "issues.create", "policy": ActionPolicy.ASK},
        {"action_type": "issues.invalid", "policy": "UNKNOWN"},
        {"policy": "ASK"},
    ]

    assert actions_requiring_approval(actions) == ["files.upload", "issues.create"]
