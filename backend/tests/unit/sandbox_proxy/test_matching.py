import pytest
from pydantic import ValidationError

from onyx.db.enums import ActionPolicy, IntegrationKind
from onyx.sandbox_proxy.matching import (
    AllMatchedActions,
    GatedTarget,
    MatchedAction,
    actions_requiring_approval,
)


def _action(
    action_type: str, policy: ActionPolicy, action_id: int | None = None
) -> MatchedAction:
    return MatchedAction(
        action_type=action_type,
        display_name=action_type,
        description="description",
        policy=policy,
        action_id=action_id,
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
        _action("issues.create", ActionPolicy.ASK, action_id=4),
        _action("issues.read", ActionPolicy.ALWAYS, action_id=5),
        _action("issues.create", ActionPolicy.ASK, action_id=4),
        _action("files.upload", ActionPolicy.ASK),
    ]

    assert actions_requiring_approval(actions) == ["id:4", "key:files.upload"]


def test_actions_requiring_approval_from_persisted_action_dicts() -> None:
    actions = [
        _action("files.upload", ActionPolicy.ASK).model_dump(mode="json"),
        _action("issues.read", ActionPolicy.ALWAYS).model_dump(mode="json"),
        _action("issues.create", ActionPolicy.ASK, action_id=9).model_dump(
            mode="json"
        ),
        {
            **_action("issues.invalid", ActionPolicy.ASK).model_dump(),
            "policy": "UNKNOWN",
        },
        {"policy": "ASK"},
    ]

    assert actions_requiring_approval(actions) == ["id:9", "key:files.upload"]
