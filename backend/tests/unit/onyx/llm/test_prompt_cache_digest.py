"""The prompt cache digest changes exactly when a rebuilt request can no
longer read the cache entry of the request that a turn sent."""

from onyx.llm.interfaces import LLMConfig
from onyx.llm.model_request import prompt_cache_digest
from onyx.llm.models import (
    AssistantMessage,
    GenerationOptions,
    GenerationRequest,
    Message,
    ReasoningEffort,
    SystemMessage,
    TextContent,
    ToolChoiceOptions,
    ToolDefinition,
    UserMessage,
)

CONFIG = LLMConfig(
    model_provider="anthropic",
    model_name="claude-haiku-4-5",
    temperature=0,
    max_input_tokens=200_000,
    model_configuration_id=1,
)


def _request(
    instructions: str = "Write for the launch team.",
    answer: str = "The plan is ready.",
    **update: object,
) -> GenerationRequest:
    messages: list[Message] = [
        SystemMessage(content="You are Onyx.", cacheable=True),
        # Project and agent instructions: a user message before the conversation.
        UserMessage(content=instructions, cacheable=True),
        UserMessage(id="question", content="Prepare the plan.", cacheable=True),
        AssistantMessage(
            id="answer", content=[TextContent(text=answer)], cacheable=True
        ),
        UserMessage(content="Reminder: cite sources."),
    ]
    request = GenerationRequest(
        messages=messages,
        system_prompt="Answer briefly.",
        tools=[ToolDefinition(name="search", description="Search.", parameters={})],
        options=GenerationOptions(max_tokens=100),
    )
    return request.model_copy(update=update)


def test_digest_follows_the_cached_head_of_the_request() -> None:
    digest = prompt_cache_digest(_request(), CONFIG)

    # Instructions before the conversation change the cached prefix.
    assert prompt_cache_digest(_request("Write for finance."), CONFIG) != digest
    assert (
        prompt_cache_digest(_request(allowed_tool_names=frozenset({"search"})), CONFIG)
        != digest
    )
    options = GenerationOptions(max_tokens=100, tool_choice=ToolChoiceOptions.NONE)
    assert prompt_cache_digest(_request(options=options), CONFIG) != digest
    options = GenerationOptions(max_tokens=100, reasoning_effort=ReasoningEffort.HIGH)
    assert prompt_cache_digest(_request(options=options), CONFIG) != digest

    # The output limit, model output and the uncached tail do not key it.
    assert (
        prompt_cache_digest(_request(options=GenerationOptions(max_tokens=200)), CONFIG)
        == digest
    )
    assert prompt_cache_digest(_request(answer="Done."), CONFIG) == digest
    rebuilt = _request()
    rebuilt.messages[-1] = UserMessage(content="Another reminder.")
    assert prompt_cache_digest(rebuilt, CONFIG) == digest


def test_digest_follows_the_model_configuration() -> None:
    request = _request()
    digest = prompt_cache_digest(request, CONFIG)

    for update in (
        {"model_configuration_id": 2},
        {"model_provider": "bedrock"},
        {"api_base": "https://llm-proxy.example.com"},
        {"custom_config": {"ANTHROPIC_API_BASE": "https://llm-proxy.example.com"}},
        {"model_name": "claude-sonnet-4-5"},
    ):
        assert prompt_cache_digest(request, CONFIG.model_copy(update=update)) != digest
    # Credentials and sampling settings do not address another cache.
    assert (
        prompt_cache_digest(
            request, CONFIG.model_copy(update={"api_key": "other", "temperature": 1})
        )
        == digest
    )


def test_digest_follows_the_settings_that_shape_the_provider_request() -> None:
    request = _request()
    digest = prompt_cache_digest(request, CONFIG)

    # Reasoning settings resolve AUTO into the provider's thinking settings.
    for update in (
        {"reasoning_effort_default": ReasoningEffort.HIGH},
        {"reasoning_effort_user_default": ReasoningEffort.LOW},
        {"reasoning_effort_max": ReasoningEffort.MEDIUM},
        {"supports_reasoning": True},
        {"supports_images": False},
    ):
        assert prompt_cache_digest(request, CONFIG.model_copy(update=update)) != digest

    gateway = CONFIG.model_copy(update={"model_provider": "bifrost"})
    responses = gateway.model_copy(
        update={"custom_config": {"bifrost_api_mode": "responses"}}
    )
    chat = gateway.model_copy(
        update={"custom_config": {"bifrost_api_mode": "chat_completions"}}
    )
    assert prompt_cache_digest(request, responses) != prompt_cache_digest(request, chat)


def test_digest_follows_routing_but_not_credentials_in_custom_config() -> None:
    request = _request()
    vertex = CONFIG.model_copy(
        update={
            "model_provider": "vertex_ai",
            "custom_config": {
                "vertex_project": "launch",
                "vertex_location": "us-east5",
                "vertex_credentials": '{"private_key": "one"}',
            },
        }
    )
    bedrock = CONFIG.model_copy(
        update={
            "model_provider": "bedrock",
            "custom_config": {
                "AWS_REGION_NAME": "us-east-1",
                "AWS_ACCESS_KEY_ID": "id-one",
                "AWS_SECRET_ACCESS_KEY": "secret-one",
            },
        }
    )

    for config, routing, credentials in (
        (
            vertex,
            {"vertex_location": "europe-west1"},
            {"vertex_credentials": '{"private_key": "two"}'},
        ),
        (vertex, {"vertex_project": "finance"}, None),
        (
            bedrock,
            {"AWS_REGION_NAME": "us-west-2"},
            {"AWS_ACCESS_KEY_ID": "id-two", "AWS_SECRET_ACCESS_KEY": "secret-two"},
        ),
    ):
        digest = prompt_cache_digest(request, config)
        custom = config.custom_config or {}
        moved = config.model_copy(update={"custom_config": {**custom, **routing}})
        assert prompt_cache_digest(request, moved) != digest
        if credentials is not None:
            rotated = config.model_copy(
                update={"custom_config": {**custom, **credentials}}
            )
            assert prompt_cache_digest(request, rotated) == digest


def test_digest_keeps_routing_keys_that_contain_a_credential_word() -> None:
    request = _request()
    portkey = CONFIG.model_copy(
        update={
            "model_provider": "portkey",
            "custom_config": {"portkey_api_mode": "chat"},
        }
    )
    messages = portkey.model_copy(
        update={"custom_config": {"portkey_api_mode": "messages"}}
    )
    assert prompt_cache_digest(request, portkey) != prompt_cache_digest(
        request, messages
    )
