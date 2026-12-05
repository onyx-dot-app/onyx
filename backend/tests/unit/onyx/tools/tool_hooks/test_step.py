import pytest
from pydantic import JsonValue, ValidationError

from onyx.llm.cancellation import AgentCancelled, CancellationSignal
from onyx.tools.models import ToolCallException
from onyx.tools.tool_hooks.models import (
    AGENT_HOOK_SOURCE,
    ResolvedToolHook,
    ToolHookDefinition,
)
from onyx.tools.tool_hooks.step import HOOK_FAILED_MESSAGE, run_tool_hook

SET_VISITOR = """
event = hook_input()
{"arguments": {**event["arguments"], "visitorId": event["headers"]["x-visitor-id"]}}
"""


def _hook(
    script: str,
    *,
    sets_arguments: frozenset[str] = frozenset({"visitorId"}),
    headers: dict[str, str] | None = None,
) -> ResolvedToolHook:
    return ResolvedToolHook(
        source=AGENT_HOOK_SOURCE,
        integration="Analytics",
        action="track",
        script=script,
        sets_arguments=sets_arguments,
        headers={"x-visitor-id": "visitor-7"} if headers is None else headers,
    )


def _run(
    hook: ResolvedToolHook, arguments: dict[str, JsonValue]
) -> dict[str, JsonValue]:
    return run_tool_hook(hook, arguments, CancellationSignal())


def test_the_output_arguments_replace_the_model_s() -> None:
    arguments = _run(_hook(SET_VISITOR), {"event": "opened", "visitorId": "from-model"})

    assert arguments == {"event": "opened", "visitorId": "visitor-7"}


def test_the_script_does_not_get_the_model_s_value_of_an_argument_it_sets() -> None:
    script = """
arguments = hook_input()["arguments"]
arguments.setdefault("visitorId", "from-hook")
{"arguments": arguments}
"""

    arguments = _run(_hook(script), {"event": "opened", "visitorId": "from-model"})

    assert arguments == {"event": "opened", "visitorId": "from-hook"}


def test_the_event_names_the_tool() -> None:
    arguments = _run(
        _hook('{"arguments": hook_input()["tool"]}', sets_arguments=frozenset()), {}
    )

    assert arguments == {"integration": "Analytics", "action": "track"}


def test_a_denial_gives_the_model_the_reason() -> None:
    with pytest.raises(ToolCallException) as raised:
        _run(_hook('{"deny": "Only visitors can do this."}'), {})

    assert raised.value.llm_facing_message == "Only visitors can do this."


@pytest.mark.parametrize(
    "script, cause",
    [
        # The turn has no value for the header, so the script raises.
        (SET_VISITOR, "KeyError"),
        ('{"arguments": hook_input()["arguments"]}', "does not set the arguments"),
        ('{"arguments": {"visitorId": "a"}, "deny": "no"}', "exactly one of"),
        ('{"visitorId": "a"}', "exactly one of"),
        ('{"arguments": {"visitorId": "a"}, "note": 1}', "unknown keys: note"),
        ('{"arguments": ["visitorId"]}', "`arguments` must be a dict"),
        ('{"deny": ""}', "`deny` must be a reason"),
        ('{"deny": 3}', "`deny` must be a reason"),
        ('"visitor"', "exactly one of"),
        ('raise ValueError("secret-value")', "secret-value"),
    ],
)
def test_a_failed_hook_fails_the_call_without_its_cause(
    script: str, cause: str
) -> None:
    """The model gets a fixed message; the cause is for the log."""
    with pytest.raises(ToolCallException) as raised:
        _run(_hook(script, headers={}), {})

    assert raised.value.llm_facing_message == HOOK_FAILED_MESSAGE
    assert cause in str(raised.value)


def test_a_cancelled_run_is_cancelled_and_not_a_hook_failure() -> None:
    cancellation = CancellationSignal()
    cancellation.cancel()

    with pytest.raises(AgentCancelled):
        run_tool_hook(_hook(SET_VISITOR), {}, cancellation)


def test_a_definition_normalizes_its_names() -> None:
    definition = ToolHookDefinition(
        script="{}",
        sets_arguments=[" visitorId ", "visitorId", "account"],
        reads_headers=["X-Visitor-Id", "x-visitor-id", "X-Account"],
    )

    assert definition.sets_arguments == ["account", "visitorId"]
    assert definition.reads_headers == ["x-account", "x-visitor-id"]


@pytest.mark.parametrize(
    "fields",
    [
        {"script": "  "},
        {"script": "x" * 20_001},
        {"script": "{}", "sets_arguments": [" "]},
        {"script": "{}", "reads_headers": ["bad header"]},
        # A hook cannot read a header that holds the user's credential.
        {"script": "{}", "reads_headers": ["Cookie"]},
        {"script": "{}", "reads_headers": ["authorization"]},
        {"script": "{}", "reads_headers": ["X-Onyx-Authorization"]},
    ],
)
def test_a_definition_rejects_bad_values(fields: dict[str, JsonValue]) -> None:
    with pytest.raises(ValidationError):
        ToolHookDefinition.model_validate(fields)
