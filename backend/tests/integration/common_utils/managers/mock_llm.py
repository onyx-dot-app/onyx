import re
from uuid import uuid4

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
from onyx.llm.constants import LlmProviderNames
from onyx.server.manage.llm.models import (
    DefaultModel,
    LLMProviderUpsertRequest,
    ModelConfigurationUpsertRequest,
)
from onyx.tools.tool_implementations.code_mode.shapes import (
    OPENAI_CODE_MODE,
    CodeModeShape,
)
from tests.integration.common_utils.constants import API_SERVER_URL
from tests.integration.common_utils.http_client import client
from tests.integration.common_utils.managers.llm_provider import LLMProviderManager
from tests.integration.common_utils.test_models import DATestLLMProvider, DATestUser
from tests.integration.mock_services.mock_llm_server.models import (
    Conversation,
    RecordedRequest,
    Reply,
    RequestConditions,
    Script,
    ScriptState,
    ToolCall,
)

# Onyx special-cases some model names (claude, qwen, gpt-6-sol.x, catalog models).
MOCK_LLM_MODEL_NAME = "mock-model"
# A mock model name that gets the Claude tool family (LLMConfig.tool_family).
CLAUDE_MOCK_LLM_MODEL_NAME = "claude-sonnet-4-5-mock"
# Deep Research needs at least 50000.
MOCK_LLM_MAX_INPUT_TOKENS = 200000


def requires_code_mode(enabled: bool) -> pytest.MarkDecorator:
    """Run the test only when the server's code mode (CODE_MODE_ENABLED) is
    `enabled`. CI runs the chat suites once in each mode."""
    return pytest.mark.skipif(
        CODE_MODE_ENABLED != enabled,
        reason=f"needs CODE_MODE_ENABLED={str(enabled).lower()}",
    )


def tool_call_reply(
    *calls: ToolCall,
    tool_choice: str | None = None,
    required: bool = True,
    conditions: RequestConditions | None = None,
    shape: CodeModeShape = OPENAI_CODE_MODE,
) -> Reply:
    """A reply that calls tools the way the server offers them: native tool
    calls, or with code mode on, one program of `shape`'s run tool that awaits
    each call in order. A program calls a tool as `tools.<name>`, with the other
    characters of its name as `_`; it can call a deferred (MCP or custom)
    function without `tool_search`. The
    program call takes the first call's id, so a later reply can wait for
    `has_results_for=[calls[0].id]` in both modes. `conditions` holds more
    checks; its offered tools add to the called ones, and `tool_choice`, when
    set, replaces its tool choice."""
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
    program = "\n".join(
        f"await tools.{re.sub(r'[^0-9A-Za-z_]', '_', call.name)}("
        + ", ".join(f"{name}={value!r}" for name, value in call.arguments.items())
        + ")"
        for call in calls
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


class MockLLMManager:
    """LLM providers that point at the mock LLM server."""

    @staticmethod
    def create(
        api_base: str,
        user_performing_action: DATestUser,
        model_name: str = MOCK_LLM_MODEL_NAME,
        make_default: bool = True,
    ) -> DATestLLMProvider:
        upsert_request = LLMProviderUpsertRequest(
            name=f"mock-llm-{uuid4()}",
            provider=LlmProviderNames.OPENAI_COMPATIBLE,
            api_key="sk-mock-llm-server",
            api_base=api_base,
            api_version=None,
            custom_config=None,
            is_public=True,
            groups=[],
            personas=[],
            model_configurations=[
                ModelConfigurationUpsertRequest(
                    name=model_name,
                    is_visible=True,
                    max_input_tokens=MOCK_LLM_MAX_INPUT_TOKENS,
                    display_name=model_name,
                    supports_image_input=False,
                )
            ],
            api_key_changed=True,
        )
        response = client.put(
            f"{API_SERVER_URL}/admin/llm/provider?is_creation=true",
            json=upsert_request.model_dump(),
            headers=user_performing_action.headers,
        )
        response.raise_for_status()
        data = response.json()
        provider = DATestLLMProvider(
            id=data["id"],
            name=data["name"],
            provider=data["provider"],
            api_key=data["api_key"],
            default_model_name=model_name,
            is_public=data["is_public"],
            is_auto_mode=data.get("is_auto_mode", False),
            groups=data["groups"],
            personas=data.get("personas", []),
            api_base=data["api_base"],
            api_version=data["api_version"],
            model_configuration_ids=[
                mc["id"]
                for mc in data.get("model_configurations", [])
                if mc.get("id") is not None
            ],
        )
        if not make_default:
            return provider
        try:
            _set_default(
                DefaultModel(provider_id=provider.id, model_name=model_name),
                user_performing_action,
            )
        except Exception:
            LLMProviderManager.delete(
                provider, user_performing_action=user_performing_action
            )
            raise
        return provider

    @staticmethod
    def delete(
        provider: DATestLLMProvider,
        previous_default: DefaultModel | None,
        user_performing_action: DATestUser,
    ) -> None:
        """Restore `previous_default`, then delete the provider. With no previous
        default, the mock provider is the default, so the delete is forced."""
        if previous_default is not None:
            _set_default(previous_default, user_performing_action)
        LLMProviderManager.delete(
            provider,
            user_performing_action=user_performing_action,
            force=previous_default is None,
        )


def _set_default(default: DefaultModel, user_performing_action: DATestUser) -> None:
    response = client.post(
        f"{API_SERVER_URL}/admin/llm/default",
        json=default.model_dump(),
        headers=user_performing_action.headers,
    )
    response.raise_for_status()
