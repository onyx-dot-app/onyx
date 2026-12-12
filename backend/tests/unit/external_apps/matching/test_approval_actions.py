from onyx.db.enums import ActionPolicy
from onyx.external_apps.matching.engine import MatchedAction, actions_requiring_approval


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


def test_actions_requiring_approval_from_live_matched_actions() -> None:
    actions = [
        _action("slack.messages.write", ActionPolicy.ASK, action_id=4),
        _action("slack.channels.read", ActionPolicy.ALWAYS, action_id=5),
        _action("slack.messages.write", ActionPolicy.ASK, action_id=4),
        _action("slack.files.upload", ActionPolicy.ASK),
    ]

    assert actions_requiring_approval(actions) == [
        "id:4",
        "key:slack.files.upload",
    ]


def test_actions_requiring_approval_from_persisted_action_dicts() -> None:
    actions = [
        _action("slack.files.upload", ActionPolicy.ASK).model_dump(mode="json"),
        _action("slack.channels.read", ActionPolicy.ALWAYS).model_dump(mode="json"),
        _action("slack.messages.write", ActionPolicy.ASK, action_id=9).model_dump(
            mode="json"
        ),
        {
            **_action("slack.invalid", ActionPolicy.ASK).model_dump(),
            "policy": "UNKNOWN",
        },
        {"policy": "ASK"},
    ]

    assert actions_requiring_approval(actions) == [
        "id:9",
        "key:slack.files.upload",
    ]
