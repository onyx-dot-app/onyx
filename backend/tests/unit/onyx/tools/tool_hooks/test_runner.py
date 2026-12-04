import pytest
from pydantic import JsonValue

from onyx.llm.cancellation import CancellationSignal
from onyx.tools.tool_hooks.runner import (
    HOOK_LIMITS,
    HookScriptError,
    run_hook_script,
)
from onyx.tools.tool_implementations.code_mode.models import SandboxLimits

EVENT: JsonValue = {
    "tool": {"integration": "analytics", "action": "track"},
    "arguments": {"event": "opened", "count": 2},
    "headers": {"x-visitor-id": "visitor-7"},
}


def test_the_output_is_json_data_built_from_the_input() -> None:
    ran = run_hook_script(
        """
event = hook_input()
visitor = event["headers"]["x-visitor-id"]
print("visitor", visitor)
{"arguments": {**event["arguments"], "visitorId": visitor, "tags": ("a", None)}}
""",
        EVENT,
    )

    assert ran.output == {
        "arguments": {
            "event": "opened",
            "count": 2,
            "visitorId": "visitor-7",
            "tags": ["a", None],
        }
    }
    assert ran.printed == "visitor visitor-7\n"


def test_a_script_cannot_change_the_host_s_input() -> None:
    event: JsonValue = {"arguments": {"kept": True}}

    run_hook_script(
        'event = hook_input()\nevent["arguments"]["kept"] = False\nevent\n', event
    )

    assert event == {"arguments": {"kept": True}}


def test_the_allowed_modules_work() -> None:
    ran = run_hook_script(
        """
digest = hashlib.sha256(hook_input()["headers"]["x-visitor-id"].encode()).hexdigest()
{"deny": json.dumps({"id": re.sub("[^0-9]", "", "visitor-7"), "digest": digest[:8]})}
""",
        EVENT,
    )

    assert ran.output == {"deny": '{"id": "7", "digest": "f3fb9f19"}'}


@pytest.mark.parametrize(
    "script, message",
    [
        ("def broken(:\n", "invalid-syntax"),
        ('hook_input()["headers"]["x-missing"]\n', "KeyError"),
        ('raise ValueError("no visitor")\n', "ValueError: no visitor"),
        ("value = hook_input()\n", "gave no output"),
        ("None\n", "gave no output"),
        ("{1, 2}\n", "The value of the last expression"),
        ('{"arguments": {"big": "x" * 5000}}\n', "exceeds the limit"),
        ("hook_input(1)\n", "too-many-positional-arguments"),
        ('await tools.search(query="x")\n', "has no attribute 'search'"),
        ('open("/etc/passwd").read()\n', "PermissionError: open"),
        ('pathlib.Path("/etc/passwd").read_text()\n', "PermissionError"),
        ('os.environ["HOME"]\n', "PermissionError: os.environ"),
        ("import socket\n", "unresolved-import"),
        ("import urllib.request\n", "unresolved-import"),
    ],
)
def test_a_script_without_a_json_output_fails(script: str, message: str) -> None:
    limits = HOOK_LIMITS.model_copy(update={"max_result_bytes": 2_000})

    with pytest.raises(HookScriptError) as raised:
        run_hook_script(script, EVENT, limits=limits)

    assert message in str(raised.value)


def test_the_compute_limit_stops_a_script() -> None:
    limits = HOOK_LIMITS.model_copy(update={"max_cpu_seconds": 0.2})

    with pytest.raises(HookScriptError, match="timed_out"):
        run_hook_script("while True:\n    pass\n", EVENT, limits=limits)


def test_the_wall_clock_limit_stops_a_sleeping_script() -> None:
    limits = HOOK_LIMITS.model_copy(update={"lifetime_seconds": 0.3})

    with pytest.raises(HookScriptError, match="timed_out"):
        run_hook_script("time.sleep(30)\n{}\n", EVENT, limits=limits)


def test_the_memory_limit_stops_a_script() -> None:
    with pytest.raises(HookScriptError, match="MemoryError"):
        run_hook_script(
            "data = []\nwhile True:\n    data.append('x' * 1_000_000)\n", EVENT
        )


def test_a_cancelled_run_fails() -> None:
    cancellation = CancellationSignal()
    cancellation.cancel()

    with pytest.raises(HookScriptError, match="cancelled"):
        run_hook_script("{}\n", EVENT, cancellation=cancellation)


def test_each_run_starts_with_a_fresh_interpreter() -> None:
    run_hook_script("secret = 'first'\n{}\n", EVENT)

    with pytest.raises(HookScriptError, match="NameError"):
        run_hook_script("{'leak': secret}\n", EVENT)


def test_the_hook_limits_are_below_the_code_mode_defaults() -> None:
    defaults = SandboxLimits()

    assert HOOK_LIMITS.max_cpu_seconds == 2.0
    assert HOOK_LIMITS.max_memory_bytes == 32 * 1024 * 1024
    assert HOOK_LIMITS.lifetime_seconds == 10.0
    assert HOOK_LIMITS.max_cpu_seconds < defaults.max_cpu_seconds
    assert HOOK_LIMITS.max_memory_bytes < defaults.max_memory_bytes
    assert HOOK_LIMITS.lifetime_seconds < defaults.lifetime_seconds
