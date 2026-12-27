import re

import httpx2
import pytest
from tenacity import (
    RetryError,
    Retrying,
    retry_if_result,
    stop_before_delay,
    wait_fixed,
)

from onyx.configs.chat_configs import CODE_MODE_ENABLED
from onyx.tools.tool_implementations.code_mode.shapes import (
    OPENAI_CODE_MODE,
    CodeModeShape,
)
from tests.integration.mock_services.mock_llm_server.models import (
    Conversation,
    RecordedRequest,
    Reply,
    RequestConditions,
    Script,
    ScriptState,
    ToolCall,
)

MOCK_LLM_MODEL_NAME = "mock-model"
CLAUDE_MOCK_LLM_MODEL_NAME = "claude-sonnet-4-5-mock"
MOCK_IMAGE_MODEL_NAME = "mock-image-model"
MOCK_LLM_API_KEY = "sk-mock-llm-server"
# Deep Research needs at least 50000.
MOCK_LLM_MAX_INPUT_TOKENS = 200000

_mock_llm_api_base: str | None = None


def set_mock_llm_api_base(api_base: str | None) -> None:
    """Register the script that an OpenAI-compatible provider with no
    `api_base` uses. The integration conftest registers one that answers every
    turn."""
    global _mock_llm_api_base
    _mock_llm_api_base = api_base


def mock_llm_api_base() -> str:
    if _mock_llm_api_base is None:
        raise RuntimeError(
            "The mock LLM server is not running. The integration conftest "
            "starts it for each session."
        )
    return _mock_llm_api_base


def requires_code_mode(enabled: bool) -> pytest.MarkDecorator:
    """Run the test only when the server's code mode (CODE_MODE_ENABLED) is
    `enabled`. CI runs the chat suites once in each mode."""
    return pytest.mark.skipif(
        CODE_MODE_ENABLED != enabled,
        reason=f"needs CODE_MODE_ENABLED={str(enabled).lower()}",
    )


def program_call_result(request: RecordedRequest, call_id: str) -> str | None:
    """The result of the call `call_id` in `request`: the tool result of that
    id, or with code mode on, what a `tool_call_reply(print_results=True)`
    program printed for it."""
    if not CODE_MODE_ENABLED:
        return request.tool_result(call_id)
    prefix = f"{call_id} "
    return next(
        (
            line.removeprefix(prefix)
            for message in request.messages
            if message.role == "tool"
            for line in message.content.splitlines()
            if line.startswith(prefix)
        ),
        None,
    )


def tool_call_reply(
    *calls: ToolCall,
    tool_choice: str | None = None,
    required: bool = True,
    conditions: RequestConditions | None = None,
    shape: CodeModeShape = OPENAI_CODE_MODE,
    print_results: bool = False,
) -> Reply:
    """A reply that calls tools the way the server offers them: native tool
    calls, or with code mode on, one program of `shape`'s run tool that awaits
    each call in order. A program calls a tool as `tools.<name>`, with the other
    characters of its name as `_`; it can call a deferred (MCP or custom)
    function without `tool_search`. The
    program call takes the first call's id, so a later reply can wait for
    `has_results_for=[calls[0].id]` in both modes. `conditions` holds more
    checks; its offered tools add to the called ones, and `tool_choice`, when
    set, replaces its tool choice. With `print_results`, the program prints
    one line per call: its id, then the result as JSON or the error, which
    `program_call_result` reads; one failed call does not stop the others."""
    base = conditions or RequestConditions()
    if not CODE_MODE_ENABLED:
        return Reply(
            tool_calls=list(calls),
            conditions=base.model_copy(
                update={
                    "offers": [*base.offers, *(call.name for call in calls)],
                    "tool_choice": tool_choice or base.tool_choice,
                }
            ),
            required=required,
        )
    awaited = [
        f"await tools.{re.sub(r'[^0-9A-Za-z_]', '_', call.name)}("
        + ", ".join(f"{name}={value!r}" for name, value in call.arguments.items())
        + ")"
        for call in calls
    ]
    program = "\n".join(
        f"try:\n    print({call.id!r}, json.dumps({line}))\n"
        f"except Exception as error:\n    print({call.id!r}, error)"
        if print_results
        else line
        for call, line in zip(calls, awaited, strict=True)
    )
    return Reply(
        tool_calls=[
            ToolCall(id=calls[0].id, name=shape.run_name, arguments={"code": program})
        ],
        conditions=base.model_copy(
            update={
                "offers": [*base.offers, shape.run_name],
                "tool_choice": tool_choice or base.tool_choice,
            }
        ),
        required=required,
    )


class MockLLMScript:
    """A test's view of one script on the mock LLM server."""

    def __init__(
        self, base_url: str, script_id: str, script: Script | None = None
    ) -> None:
        self._url = f"{base_url}/scripts/{script_id}"
        self.api_base = f"{self._url}/v1"
        self._client = httpx2.Client()
        script_json = (script or Script()).model_dump(mode="json")
        self._client.put(self._url, json=script_json).raise_for_status()

    def conversation(
        self, name: str, *replies: Reply, conditions: RequestConditions | None = None
    ) -> None:
        conversation = Conversation(
            name=name,
            conditions=conditions or RequestConditions(),
            replies=list(replies),
        )
        response = self._client.post(
            f"{self._url}/conversations",
            json=conversation.model_dump(mode="json"),
        )
        response.raise_for_status()

    def release_gate(self, gate_id: str) -> None:
        """Allow a paused response to emit its remaining chunks."""
        self._client.post(f"{self._url}/gates/{gate_id}/release").raise_for_status()

    def _state(self) -> ScriptState:
        response = self._client.get(self._url)
        response.raise_for_status()
        return ScriptState.model_validate(response.json())

    @property
    def requests(self) -> list[RecordedRequest]:
        return self._state().requests

    def requests_in(self, name: str) -> list[RecordedRequest]:
        return [r for r in self.requests if r.conversation == name]

    def wait_for_requests(
        self, name: str, count: int, *, timeout: float, failure_message: str
    ) -> None:
        poll = Retrying(
            retry=retry_if_result(lambda requests: len(requests) < count),
            stop=stop_before_delay(timeout),
            wait=wait_fixed(0.2),
        )
        try:
            poll(self.requests_in, name)
        except RetryError as exc:
            raise AssertionError(failure_message) from exc

    def verify(self) -> None:
        """Fail on unmatched requests or unused required replies."""
        state = self._state()
        problems = [
            f"request {index} ({request.error}): tools={request.tools} "
            f"tool_choice={request.tool_choice} "
            f"tool_results={request.tool_result_ids()} "
            f"prompt_start={request.prompt_text[:300]!r}"
            for index, request in enumerate(state.requests)
            if request.error is not None
        ]
        problems.extend(f"unused {reply}" for reply in state.pending_required)
        if not problems:
            return
        default_replies = [
            f"request {index}: tools={request.tools} "
            f"prompt_start={request.prompt_text[:120]!r}"
            for index, request in enumerate(state.requests)
            if request.used_default_reply
        ]
        message = "mock LLM script was not followed:\n  " + "\n  ".join(problems)
        if default_replies:
            message += "\nserved by the default reply:\n  "
            message += "\n  ".join(default_replies)
        raise AssertionError(message)

    def close(self) -> None:
        try:
            self._client.delete(self._url)
        finally:
            self._client.close()
