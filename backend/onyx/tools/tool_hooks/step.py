"""The hook steps of a tool call: run each hook of the tool and check its
output."""

from collections.abc import Collection, Sequence

from pydantic import BaseModel, ConfigDict, JsonValue

from onyx.llm.cancellation import CancellationSignal
from onyx.tools.models import ToolCallException
from onyx.tools.tool_hooks.models import ResolvedToolHook
from onyx.tools.tool_hooks.runner import HookScriptError, run_hook_script
from onyx.utils.logger import setup_logger

logger = setup_logger()

# What the model sees when a hook fails. The cause goes to the log: it can
# hold the script's text and the values that the model must not see.
HOOK_FAILED_MESSAGE = (
    "This tool cannot run: a hook for it failed. Tell the user that an admin "
    "must check the hooks of this action."
)
MAX_DENY_REASON_CHARS = 2_000


class ArgumentStep(BaseModel):
    """One step that sets arguments before a tool call: a hook, or the
    agent's argument overrides."""

    model_config = ConfigDict(frozen=True)

    # How an error names the step.
    label: str
    sets_arguments: frozenset[str]


def _failed(hook: ResolvedToolHook, cause: str) -> ToolCallException:
    return ToolCallException(
        f"{hook.source.label} for {hook.integration}/{hook.action} failed: {cause}",
        HOOK_FAILED_MESSAGE,
    )


def argument_conflict_message(steps: Sequence[ArgumentStep]) -> str | None:
    """The error for the first argument that two of ``steps`` set, or None.
    It names both steps and the argument, never a value."""
    owners: dict[str, ArgumentStep] = {}
    for step in steps:
        for argument in sorted(step.sets_arguments):
            first = owners.setdefault(argument, step)
            if first is not step:
                return (
                    f"{first.label} and {step.label} both set the {argument!r} "
                    "argument. An admin must remove one of them."
                )
    return None


def check_no_argument_conflict(steps: Sequence[ArgumentStep]) -> None:
    """Raise ToolCallException when two of ``steps`` set one argument: the
    call does not run with a value that one of them did not choose."""
    message = argument_conflict_message(steps)
    if message is not None:
        raise ToolCallException(message, f"This tool cannot run: {message}")


def hook_steps(hooks: Collection[ResolvedToolHook]) -> list[ArgumentStep]:
    return [
        ArgumentStep(label=hook.source.label, sets_arguments=hook.sets_arguments)
        for hook in hooks
    ]


def run_tool_hook(
    hook: ResolvedToolHook,
    arguments: dict[str, JsonValue],
    cancellation: CancellationSignal,
) -> dict[str, JsonValue]:
    """The arguments that the tool runs with: the script's output for
    ``arguments``.

    Raises ToolCallException when the script denies the call, with its reason
    for the model, and when the hook fails: the script does not complete, or
    its output is not exactly one of ``arguments`` and ``deny``, or lacks an
    argument that the hook declares. A cancelled run raises AgentCancelled.
    """
    event: dict[str, JsonValue] = {
        "tool": {"integration": hook.integration, "action": hook.action},
        # The model does not choose an argument that the hook sets, so a
        # script that keeps a value it got cannot keep the model's.
        "arguments": {
            name: value
            for name, value in arguments.items()
            if name not in hook.sets_arguments
        },
        "headers": dict(hook.headers),
    }
    try:
        output = run_hook_script(hook.script, event, cancellation=cancellation).output
    except HookScriptError as error:
        cancellation.check()
        raise _failed(hook, str(error)) from error
    if not isinstance(output, dict) or len(output.keys() & {"arguments", "deny"}) != 1:
        raise _failed(
            hook, "the output must be a dict with exactly one of `arguments` and `deny`"
        )
    unknown = sorted(output.keys() - {"arguments", "deny"})
    if unknown:
        raise _failed(hook, f"the output has unknown keys: {', '.join(unknown)}")
    if "deny" in output:
        reason = output["deny"]
        if not isinstance(reason, str) or not reason.strip():
            raise _failed(hook, "`deny` must be a reason that is not empty")
        reason = reason.strip()[:MAX_DENY_REASON_CHARS]
        raise ToolCallException(
            f"{hook.source.label} for {hook.integration}/{hook.action} denied the "
            f"call: {reason}",
            reason,
        )
    result = output["arguments"]
    if not isinstance(result, dict):
        raise _failed(hook, "`arguments` must be a dict")
    missing = sorted(hook.sets_arguments - result.keys())
    if missing:
        raise _failed(
            hook, f"the output does not set the arguments: {', '.join(missing)}"
        )
    return result
