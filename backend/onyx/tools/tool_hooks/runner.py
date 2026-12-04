"""Run a tool hook script in the Monty sandbox and return its JSON output."""

from collections.abc import Callable

from pydantic import BaseModel, ConfigDict, JsonValue
from pydantic_monty import Monty

from onyx.llm.cancellation import CancellationSignal
from onyx.tools.tool_implementations.code_mode.models import (
    ExternalCall,
    ParkedProgram,
    SandboxLimits,
)
from onyx.tools.tool_implementations.code_mode.sandbox import (
    PRELUDE_STUBS,
    YIELD_CONTROL_STUB,
    StdoutCollector,
    execute_program,
    sandbox_pool,
)

HOOK_INPUT_FUNCTION = "hook_input"
# A hook runs before each call of its tool, so its limits are far below those
# of a code mode program. It has no tool functions, so its lifetime is its own
# compute time plus the wait of its sleeps.
HOOK_LIMITS = SandboxLimits(
    lifetime_seconds=10.0,
    max_tool_calls=1,
    max_output_chars=16_000,
    # Bounds the output, which holds the tool arguments.
    max_result_bytes=1024 * 1024,
    max_memory_bytes=32 * 1024 * 1024,
    max_cpu_seconds=2.0,
)
# Characters of printed text kept for the script's author.
MAX_PRINTED_CHARS = 16_000

_STUBS = f"""from typing import Any


{PRELUDE_STUBS}


{YIELD_CONTROL_STUB}


def {HOOK_INPUT_FUNCTION}() -> dict[str, Any]:
    \"\"\"The event of this call: the tool, the model's arguments and the headers.\"\"\"
    ...
"""


class HookScriptError(Exception):
    """A hook script did not give an output. The message can hold the script's
    own text and values, so it is for the log and the script's author, not for
    the model."""


class HookScriptRun(BaseModel):
    model_config = ConfigDict(frozen=True)

    # The value of the script's last expression; never None.
    output: JsonValue
    printed: str = ""


def _no_tool_functions(call: ExternalCall) -> object:
    raise RuntimeError(f"Bug: a hook script called the tool function {call}")


def run_hook_script(
    script: str,
    hook_input: JsonValue,
    *,
    cancellation: CancellationSignal | None = None,
    limits: SandboxLimits = HOOK_LIMITS,
    pool: Callable[[], Monty] = sandbox_pool,
) -> HookScriptRun:
    """Run `script` on a new sandbox worker and return its last expression.

    The script reads `hook_input` from `hook_input()`. It has the modules of a
    code mode program, no tool functions, and no network or file access.
    Raises HookScriptError when the script does not complete with a JSON value:
    a syntax error, an exception, a limit, a busy sandbox, no last expression,
    or a value that is not JSON data.
    """
    printed = StdoutCollector(MAX_PRINTED_CHARS, live_chars=0)

    def on_print(text: str) -> None:
        printed.write(text)

    result = execute_program(
        script,
        stubs=_STUBS,
        function_names=(),
        plain_functions={HOOK_INPUT_FUNCTION: lambda: hook_input},
        async_functions={},
        handler=_no_tool_functions,
        cancellation=cancellation or CancellationSignal(),
        limits=limits,
        on_print=on_print,
        on_yield=lambda: None,
        pool=pool,
        keep_value=True,
    )
    if isinstance(result, ParkedProgram):
        raise RuntimeError("Bug: a hook script parked without a park callback")
    if result.status != "completed" or result.error is not None:
        raise HookScriptError(
            f"The hook script ended with status {result.status}: "
            f"{result.error or 'no error message'}"
        )
    if result.value is None:
        raise HookScriptError(
            "The hook script gave no output: its last statement must be an "
            "expression that is not None."
        )
    return HookScriptRun(output=result.value, printed=printed.text)
