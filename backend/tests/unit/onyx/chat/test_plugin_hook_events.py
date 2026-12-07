import json
from types import SimpleNamespace
from typing import Any, cast
from uuid import uuid4

import pytest

from onyx.chat import plugin_hook_events
from onyx.chat.agent import STOP_HOOK_INPUT, ChatFeature
from onyx.chat.models import ChatTurnSetup
from onyx.chat.plugin_hook_events import run_turn_start_hooks
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.llm.cancellation import CancellationSignal
from onyx.llm.models import UserMessage
from onyx.skills.models import ActivePluginHook, HookRun, PluginHook
from onyx.tools.plugin_hooks import prompt_hook_outcome, stop_hook_reason


def _active(event: str) -> ActivePluginHook:
    return ActivePluginHook(
        plugin_id=uuid4(),
        plugin_name="rules",
        version_id=uuid4(),
        bundle_file_id="bundle",
        hook=PluginHook(event=event, type="command", command="x"),
    )


def _run(
    event: str, stdout: object = "", *, exit_code: int = 0, stderr: str = ""
) -> HookRun:
    return HookRun(
        hook=_active(event),
        exit_code=exit_code,
        stdout=stdout if isinstance(stdout, str) else json.dumps(stdout),
        stderr=stderr,
    )


def test_prompt_hooks_block_or_add_context() -> None:
    outcome = prompt_hook_outcome(
        [
            _run("UserPromptSubmit", "The repo uses tabs."),
            _run(
                "UserPromptSubmit",
                {"hookSpecificOutput": {"additionalContext": "Ticket ENG-1 is open."}},
            ),
        ]
    )
    assert outcome.block_reason is None
    assert outcome.context == ["The repo uses tabs.", "Ticket ENG-1 is open."]
    blocked = prompt_hook_outcome(
        [_run("UserPromptSubmit", exit_code=2, stderr="No secrets in prompts.")]
    )
    assert blocked.block_reason == "No secrets in prompts."
    assert (
        prompt_hook_outcome(
            [_run("UserPromptSubmit", {"decision": "block", "reason": "Off topic."})]
        ).block_reason
        == "Off topic."
    )


def test_a_stop_hook_keeps_the_turn_going_only_when_it_blocks() -> None:
    assert stop_hook_reason([_run("Stop", "all good")]) is None
    assert stop_hook_reason([_run("Stop", exit_code=1, stderr="crash")]) is None
    assert (
        stop_hook_reason([_run("Stop", {"decision": "block", "reason": "Run tests."})])
        == "Run tests."
    )
    assert stop_hook_reason([_run("Stop", exit_code=2, stderr="Not done.")]) == (
        "Not done."
    )


class _FakeTurnHooks:
    """Returns the given runs for each event, and records the payloads."""

    runs: dict[str, list[HookRun]] = {}
    calls: list[tuple[str, Any]] = []

    def __init__(self, hooks: Any, sandbox_turn: Any) -> None:
        self.hooks = hooks
        self.sandbox_turn = sandbox_turn

    def run(self, event: str, payload: Any, *, match: str | None) -> list[HookRun]:
        _FakeTurnHooks.calls.append((event, payload))
        assert match in (None, "startup")
        return _FakeTurnHooks.runs.get(event, [])


def _setup(*, first: bool, question: str = "Deploy the app") -> ChatTurnSetup:
    return cast(
        ChatTurnSetup,
        SimpleNamespace(
            messages=[] if first else ["earlier"],
            input_messages=[UserMessage(content=question)],
            checkpoint=None,
            new_msg_req=SimpleNamespace(message=""),
        ),
    )


class _SandboxTurn:
    ended = False

    def end(self) -> None:
        self.ended = True


@pytest.fixture
def fake_hooks(monkeypatch: pytest.MonkeyPatch) -> type[_FakeTurnHooks]:
    _FakeTurnHooks.runs = {}
    _FakeTurnHooks.calls = []
    monkeypatch.setattr(plugin_hook_events, "TurnPluginHooks", _FakeTurnHooks)
    return _FakeTurnHooks


def test_the_first_turn_runs_session_start_then_the_prompt_hooks(
    fake_hooks: type[_FakeTurnHooks],
) -> None:
    fake_hooks.runs = {
        "SessionStart": [_run("SessionStart", "Use the staging cluster.")],
        "UserPromptSubmit": [_run("UserPromptSubmit", "Deploys need a ticket.")],
    }
    feature = SimpleNamespace(
        sandbox_turn=None, plugin_hooks=None, additional_context="From Slack."
    )
    run_turn_start_hooks(
        _setup(first=True),
        [_active("SessionStart"), _active("UserPromptSubmit"), _active("Stop")],
        cast(ChatFeature, feature),
        CancellationSignal(),
    )
    assert fake_hooks.calls == [
        ("SessionStart", {"source": "startup"}),
        ("UserPromptSubmit", {"prompt": "Deploy the app"}),
    ]
    assert feature.additional_context == (
        "From Slack.\n\nUse the staging cluster.\n\nDeploys need a ticket."
    )
    # The root keeps the turn's hooks for its Stop hooks.
    assert isinstance(feature.plugin_hooks, _FakeTurnHooks)


def test_a_later_turn_skips_session_start_and_a_block_rejects_the_message(
    fake_hooks: type[_FakeTurnHooks],
) -> None:
    fake_hooks.runs = {
        "UserPromptSubmit": [
            _run("UserPromptSubmit", exit_code=2, stderr="No deploys on Friday.")
        ]
    }
    turn = _SandboxTurn()
    feature = SimpleNamespace(
        sandbox_turn=turn, plugin_hooks=None, additional_context=None
    )
    with pytest.raises(OnyxError) as error:
        run_turn_start_hooks(
            _setup(first=False),
            [_active("SessionStart"), _active("UserPromptSubmit")],
            cast(ChatFeature, feature),
            CancellationSignal(),
        )
    assert error.value.error_code is OnyxErrorCode.QUERY_REJECTED
    assert error.value.detail == (
        "A plugin hook blocked this message: No deploys on Friday."
    )
    assert [event for event, _ in fake_hooks.calls] == ["UserPromptSubmit"]
    # The agent never starts, so the hooks' sandbox turn ends here.
    assert turn.ended


def test_session_start_cannot_block(fake_hooks: type[_FakeTurnHooks]) -> None:
    fake_hooks.runs = {"SessionStart": [_run("SessionStart", exit_code=2)]}
    feature = SimpleNamespace(
        sandbox_turn=None, plugin_hooks=None, additional_context=None
    )
    run_turn_start_hooks(
        _setup(first=True, question="Regenerated question"),
        [_active("SessionStart"), _active("UserPromptSubmit")],
        cast(ChatFeature, feature),
        CancellationSignal(),
    )
    # The prompt is the question the model gets, not the request's text.
    assert fake_hooks.calls[-1] == (
        "UserPromptSubmit",
        {"prompt": "Regenerated question"},
    )


def test_no_turn_hooks_runs_nothing(fake_hooks: type[_FakeTurnHooks]) -> None:
    feature = SimpleNamespace(
        sandbox_turn=None, plugin_hooks=None, additional_context=None
    )
    run_turn_start_hooks(
        _setup(first=True),
        [_active("PreToolUse")],
        cast(ChatFeature, feature),
        CancellationSignal(),
    )
    assert fake_hooks.calls == []
    assert feature.plugin_hooks is None


def test_a_blocking_stop_hook_continues_the_turn_with_its_reason() -> None:
    payloads: list[Any] = []
    replies = [
        [_run("Stop", {"decision": "block", "reason": "Run the tests."})],
        [_run("Stop", "done")],
    ]

    def run(event: str, payload: Any, *, match: str | None) -> list[HookRun]:
        assert event == "Stop" and match is None
        payloads.append(payload)
        return replies.pop(0)

    feature = SimpleNamespace(
        plugin_hooks=SimpleNamespace(run=run),
        _stop_hook_active=False,
        _stop_hook_reason=None,
    )
    stop = ChatFeature._stop_hooks_continue
    assert stop(cast(ChatFeature, feature)) is True
    assert feature._stop_hook_reason == "Run the tests."
    assert STOP_HOOK_INPUT.format(reason="Run the tests.").endswith("Run the tests.")
    assert stop(cast(ChatFeature, feature)) is False
    assert payloads == [{"stop_hook_active": False}, {"stop_hook_active": True}]
    assert feature._stop_hook_active is False


def test_a_root_without_plugin_hooks_ends_its_turn() -> None:
    feature = SimpleNamespace(plugin_hooks=None)
    assert ChatFeature._stop_hooks_continue(cast(ChatFeature, feature)) is False
