"""
LiteLLM Monkey Patches

This module addresses the following issues in LiteLLM:

Status checked against LiteLLM v1.100.4 (2026-10-27):

1. Ollama Streaming Reasoning Content (_patch_ollama_chunk_parser):
   - LiteLLM's chunk_parser doesn't properly handle reasoning content in streaming
     responses from Ollama
   - Processes native "thinking" field from Ollama responses
   - Also handles <think>...</think> tags in content for models that use that format
   - Tracks reasoning state to properly separate thinking from regular content
   STATUS: STILL NEEDED - Upstream v1.100.4 strips the tags and flips its started/finished
           flags, but classifies a whole chunk one way, so text before and after a </think>
           in the same chunk lands together. Our `_in_think_tag_block` state splits it.

2. Reasoning Summary Newlines (_patch_responses_reasoning_summary_newlines):
   - LiteLLM passes through reasoning_summary_text.delta content as-is without
     separating different summary_index sections
   - Our patch inserts "\\n\\n" when the summary_index changes
   - Also normalizes terminal events (response.completed/incomplete/failed)
     whose response carries "output": null (newer Bifrost gateways, e.g.
     fronting Bedrock) — upstream iterates output and raises TypeError
   - Also turns empty function_call_arguments.delta events into no-op chunks;
     Anthropic-backed gateways open tool-call streams with an empty delta and
     upstream raises ValueError on falsy deltas
   STATUS: STILL NEEDED - v1.100.4 guards null output in terminal events and skips empty
           tool-argument deltas, but still inserts no separators between summary sections.

3. OpenAI Responses API Non-Streaming (_patch_openai_responses_transform_response):
   - LiteLLM's transform_response joins multiple reasoning summary parts with spaces
   - We prefer double newlines for readability
   STATUS: STILL NEEDED - v1.100.4 joins the parts with " "; we override to
           "\\n\\n".join() for readable section breaks. It also maps an incomplete reply
           with no message item to an empty message itself, so that part of the patch is gone.

4. Responses API Fake Streaming (_patch_openai_responses_should_fake_stream):
   - LiteLLM fake-streams (MockResponsesAPIStreamingIterator) any responses-API
     call whose model its registry doesn't recognize, buffering the whole
     generation before the first chunk. Azure custom deployments and
     OpenAI-compatible gateway aliases (Bifrost/Portkey responses mode) are
     never in the registry
   - Patched on the base OpenAIResponsesAPIConfig; AzureOpenAIResponsesAPIConfig
     inherits it (no upstream override). Models the registry explicitly marks
     supports_native_streaming=False (e.g. o1-pro) keep the fake stream
   STATUS: STILL NEEDED - v1.100.4 still treats a registry miss as "cannot stream":
           supports_native_streaming returns False when the lookup fails.

# Note: 5 and 6 suppress a warning and may fix usage info but are not strictly required
5. Responses API Usage Format Mismatch (_patch_responses_api_usage_format):
   - LiteLLM uses model_construct as a fallback in multiple places when
     ResponsesAPIResponse validation fails
   - This bypasses the usage validator, allowing chat completion format usage
     (completion_tokens, prompt_tokens) to be stored instead of Responses API format
     (input_tokens, output_tokens)
   - When model_dump() is later called, Pydantic emits a serialization warning
   STATUS: STILL NEEDED - Multiple files use model_construct which bypasses validation.

6. Logging Usage Transformation Warning (_patch_logging_assembled_streaming_response):
   - LiteLLM's _get_assembled_streaming_response transforms ResponseAPIUsage to chat
     completion format and sets it as a dict on ResponsesAPIResponse.usage
   - This replaces the proper ResponseAPIUsage object with a dict, causing Pydantic
     serialization warnings
   STATUS: STILL NEEDED - Upstream still mutates result.response.usage in place via
         setattr in v1.100.4. Our patch rebuilds the response via model_construct so the
         original ResponseAPIUsage object is preserved. Handles ResponseCompletedEvent,
         ResponseIncompleteEvent, and ResponseFailedEvent (matching upstream), and
         tolerates result.response being a plain dict (validation-fallback payloads
         from gateways whose responses litellm cannot strictly parse).

7. Explicit responses/ Prefix Ignored (_patch_responses_api_bridge_check):
   - responses_api_bridge_check only engages the completions->responses bridge when
     the model is unknown to LiteLLM's registry (model_info mode is None / lookup
     raises). Gateway model ids like "anthropic/claude-haiku-4-5" resolve in the
     registry (valid provider prefix + known tail, mode "chat"), so an explicit
     "responses/" prefix is left attached and the request is sent to
     /chat/completions with the mangled model name
   - The prefix is only ever set deliberately (Onyx API-surface routing for
     OpenAI-compatible gateways such as Bifrost and Portkey), so honor it
     unconditionally and pass the remainder through as the literal model id
   STATUS: STILL NEEDED - v1.100.4 consults the registry before honoring the prefix.

8. Thinking Dropped On Tool Turns (_patch_anthropic_keeps_requested_thinking):
   - AnthropicConfig.transform_request drops the thinking param when the last
     assistant message with tool_calls carries no thinking blocks, guarding against
     "Expected thinking or redacted_thinking, but found tool_use"
   - The guard tests `thinking is not None` rather than whether thinking is enabled,
     so it also drops the off types, thinking={"type": "disabled"} and Sonnet 5.5's
     {"type": "between_tools"}, the values that cannot produce that error: off
     thinking is the state in which Anthropic requires those blocks to be absent
   - Reasoning off then silently becomes the API's own default on every turn after a
     tool call, which on the Claude 5 line is full reasoning
   - The API also accepts enabled thinking after tool calls without thinking
     blocks. Onyx sends that only when the model chose not to think on a step or
     a replayed block's prefix changed, and the drop then keeps thinking off for
     the rest of the session. So every thinking type is kept
   - Bedrock Converse carries its own copy of the same check in
     AmazonConverseConfig._transform_request_helper, and keeps thinking under
     additionalModelRequestFields rather than at the top level, so both transforms
     are wrapped
   - AnthropicConfig.transform_request also drops output_config (the effort) for a
     model name it does not know, such as an aliased Azure deployment. Onyx sends
     it only for a model whose identity takes an effort, so the patch keeps it
   - AnthropicConfig.map_openai_params rewrites adaptive thinking to a fixed budget
     for a model name it does not know. Onyx picks the thinking shape from the
     model's identity, so the patch keeps the requested thinking
   - The Anthropic param mapping (get_optional_params) and transform_request set
     defaults and check params (max_tokens, native structured output, effort) by
     the model name they receive, and ignore base_model. An aliased deployment
     sends base_model, and the patches judge that model, so the alias gets the
     same request as the model's own name, except for the model it names
   STATUS: STILL NEEDED - v1.100.4 gates on presence, not on the thinking type, in both
           transforms, and on the routed name, not base_model, for the Anthropic
           params.

9. OpenRouter Routed Model Lost In Streams (_patch_openrouter_routed_model):
   - OpenRouter stream chunks carry the model a router (openrouter/auto) actually
     served, but CustomStreamWrapper overwrites every chunk's `model` with the
     requested name, so routed calls cannot be priced
   - Our patch keeps the served name in provider_specific_fields["routed_model"],
     which the wrapper copies through to the consumer
   STATUS: STILL NEEDED - v1.100.4 only preserves chunk models for Azure.

10. Gemini 4+ And Content-less Candidates (_patch_vertex_gemini_newer_models):
   - VertexGeminiConfig._is_gemini_3_or_newer matches the "gemini-3" substring, so
     gemini-4-argon takes the Gemini 2 path: reasoning maps to thinkingBudget,
     which Gemini 4 rejects. get_supported_openai_params also looks the bare name
     up in the registry, which lists gemini-4-argon only as vertex_ai/gemini-4-argon,
     so reasoning_effort is reported unsupported and dropped
   - _map_reasoning_effort_to_thinking_level maps medium to high outside Gemini
     3 Flash and 3.1 Pro; Gemini 4 supports medium
   - _process_candidates skips a candidate with a finishReason but no content,
     e.g. a reply whose whole output budget went to thinking. A non-streamed
     response then has no choices; streaming adds an empty choice for the same reply
   STATUS: STILL NEEDED - Fixed upstream by v1.106.4; drop once we are on it.

11. Bridge Drops User Cache Breakpoints (_patch_responses_bridge_keeps_breakpoints):
   - The completions -> responses bridge rebuilds each chat-completions `text` part
     of a user message as a bare `input_text` part, so the part's
     `prompt_cache_breakpoint` is lost. LiteLLM's own message injection points
     lose it the same way
   - Our patch copies the marker onto the converted `input_text` part
   STATUS: STILL NEEDED - v1.100.4 keeps markers only on parts that are already
           `input_text`, and LiteLLM rejects that type in a user message.

12. Eager Tool Input Streaming Dropped (_patch_anthropic_eager_input_streaming):
   - AnthropicConfig._map_tool_helper copies only the tool fields that it knows
     (cache_control, defer_loading, allowed_callers, input_examples) to the
     Anthropic tool, so `eager_input_streaming` never reaches the Claude API,
     and the API holds a tool's input until it validates it
   - Our patch copies the field onto a user-defined tool. The Claude API,
     Vertex AI, Bedrock's invoke route and Azure AI Foundry all map tools here;
     Bedrock's Converse route builds its own tool spec and drops it
   STATUS: STILL NEEDED - v1.100.4 has no `eager_input_streaming` anywhere.

"""

import re
import time
import uuid
from collections.abc import Mapping
from typing import Any, List, Optional, cast

from litellm.completion_extras.litellm_responses_transformation.transformation import (
    LiteLLMResponsesTransformationHandler,
    OpenAiResponsesToChatCompletionStreamIterator,
)
from litellm.llms.ollama.chat.transformation import OllamaChatCompletionResponseIterator
from litellm.llms.ollama.common_utils import OllamaError
from litellm.llms.openrouter.chat.transformation import (
    OpenRouterChatCompletionStreamingHandler,
)
from litellm.types.llms.vertex_ai import Candidates, GeminiThinkingConfig
from litellm.types.utils import (
    ChatCompletionUsageBlock,
    ModelResponse,
    ModelResponseStream,
)

# Original upstream chunk_parser, saved before any patching for fallback use
_original_responses_chunk_parser = (
    OpenAiResponsesToChatCompletionStreamIterator.chunk_parser
)


def _patch_ollama_chunk_parser() -> None:
    """
    Patches OllamaChatCompletionResponseIterator.chunk_parser to properly handle
    reasoning content and content in streaming responses.
    """
    if (
        getattr(  # ods: ignore[getattr]
            OllamaChatCompletionResponseIterator.chunk_parser, "__name__", ""
        )
        == "_patched_chunk_parser"
    ):
        return

    def _patched_chunk_parser(self: Any, chunk: dict) -> ModelResponseStream:
        try:
            """
            Expected chunk format:
            {
                "model": "llama3.1",
                "created_at": "2025-05-24T02:12:05.859654Z",
                "message": {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [{
                        "function": {
                            "name": "get_latest_album_ratings",
                            "arguments": {
                                "artist_name": "Taylor Swift"
                            }
                        }
                    }]
                },
                "done_reason": "stop",
                "done": true,
                ...
            }
            Need to:
            - convert 'message' to 'delta'
            - return finish_reason when done is true
            - return usage when done is true
            """
            from litellm.types.utils import Delta, StreamingChoices

            # process tool calls - if complete function arg - add id to tool call
            tool_calls = chunk["message"].get("tool_calls")
            if tool_calls is not None:
                for tool_call in tool_calls:
                    function_args = tool_call.get("function").get("arguments")
                    if function_args is not None and len(function_args) > 0:
                        is_function_call_complete = self._is_function_call_complete(
                            function_args
                        )
                        if is_function_call_complete:
                            tool_call["id"] = str(uuid.uuid4())

            # PROCESS REASONING CONTENT
            reasoning_content: Optional[str] = None
            content: Optional[str] = None
            thinking_content = chunk["message"].get("thinking")
            if thinking_content:  # Truthy check: skips None and empty string ""
                reasoning_content = thinking_content
                if self.started_reasoning_content is False:
                    self.started_reasoning_content = True
            if chunk["message"].get("content") is not None:
                message_content = chunk["message"].get("content")
                # Track whether we are inside <think>...</think> tagged content.
                in_think_tag_block = bool(
                    getattr(self, "_in_think_tag_block", False)  # ods: ignore[getattr]
                )
                if "<think>" in message_content:
                    message_content = message_content.replace("<think>", "")
                    self.started_reasoning_content = True
                    self.finished_reasoning_content = False
                    in_think_tag_block = True
                if "</think>" in message_content and self.started_reasoning_content:
                    message_content = message_content.replace("</think>", "")
                    self.finished_reasoning_content = True
                    in_think_tag_block = False

                # For native Ollama "thinking" streams, content without active
                # think tags indicates a transition into regular assistant output.
                if (
                    self.started_reasoning_content
                    and not self.finished_reasoning_content
                    and not in_think_tag_block
                    and not thinking_content
                ):
                    self.finished_reasoning_content = True

                self._in_think_tag_block = in_think_tag_block

                # When Ollama returns both "thinking" and "content" in the same
                # chunk, preserve both instead of classifying content as reasoning.
                if thinking_content and not in_think_tag_block:
                    content = message_content
                elif (
                    self.started_reasoning_content
                    and not self.finished_reasoning_content
                ):
                    reasoning_content = message_content
                else:
                    content = message_content

            delta = Delta(
                content=content,
                reasoning_content=reasoning_content,
                tool_calls=tool_calls,
            )
            if chunk["done"] is True:
                finish_reason = chunk.get("done_reason") or "stop"
                # Mirror upstream's fix for BerriAI/litellm#18922: when tool
                # calls are present, override done_reason to "tool_calls" so
                # downstream consumers branch correctly.
                if tool_calls:
                    finish_reason = "tool_calls"
                choices = [
                    StreamingChoices(
                        delta=delta,
                        finish_reason=finish_reason,
                    )
                ]
            else:
                choices = [
                    StreamingChoices(
                        delta=delta,
                    )
                ]

            usage = ChatCompletionUsageBlock(
                prompt_tokens=chunk.get("prompt_eval_count", 0),
                completion_tokens=chunk.get("eval_count", 0),
                total_tokens=chunk.get("prompt_eval_count", 0)
                + chunk.get("eval_count", 0),
            )

            return ModelResponseStream(
                id=str(uuid.uuid4()),
                object="chat.completion.chunk",
                created=int(time.time()),  # ollama created_at is in UTC
                usage=usage,
                model=chunk["model"],
                choices=choices,
            )
        except KeyError as e:
            raise OllamaError(
                message=f"KeyError: {e}, Got unexpected response from Ollama: {chunk}",
                status_code=400,
                headers={"Content-Type": "application/json"},
            )
        except Exception as e:
            raise e

    OllamaChatCompletionResponseIterator.chunk_parser = _patched_chunk_parser


def _patch_responses_reasoning_summary_newlines() -> None:
    """
    Patches OpenAiResponsesToChatCompletionStreamIterator.chunk_parser to insert
    newlines between different reasoning summary sections in streaming responses.

    LiteLLM passes through reasoning_summary_text.delta content as-is, without
    separating different summary_index sections. This patch prepends "\\n\\n" when
    the summary_index changes, producing readable section breaks.
    """
    if (
        getattr(  # ods: ignore[getattr]
            OpenAiResponsesToChatCompletionStreamIterator.chunk_parser,
            "__name__",
            "",
        )
        == "_patched_responses_chunk_parser"
    ):
        return

    def _patched_responses_chunk_parser(
        self: Any, chunk: dict
    ) -> "ModelResponseStream":
        from litellm.types.llms.openai import ResponsesAPIStreamEvents
        from litellm.types.utils import Delta, ModelResponseStream, StreamingChoices
        from pydantic import BaseModel

        parsed_chunk = chunk
        if isinstance(parsed_chunk, BaseModel):
            parsed_chunk = parsed_chunk.model_dump()

        event_type = (
            parsed_chunk.get("type") if isinstance(parsed_chunk, dict) else None
        )
        if isinstance(event_type, ResponsesAPIStreamEvents):
            event_type = event_type.value

        if event_type == "response.reasoning_summary_text.delta":
            content_part = parsed_chunk.get("delta", None)
            if content_part:
                summary_index = parsed_chunk.get("summary_index", 0)

                # Track the last summary index to insert newlines between parts
                last_summary_index = getattr(  # ods: ignore[getattr]
                    self, "_last_reasoning_summary_index", None
                )
                if (
                    last_summary_index is not None
                    and summary_index != last_summary_index
                ):
                    # New summary part started, prepend newlines to separate them
                    content_part = "\n\n" + content_part
                self._last_reasoning_summary_index = summary_index

                return ModelResponseStream(
                    choices=[
                        StreamingChoices(
                            index=cast(int, summary_index),
                            delta=Delta(reasoning_content=content_part),
                        )
                    ]
                )

        # Gateways may open tool-call streams with an empty arguments delta;
        # upstream raises on falsy deltas, so emit a no-op chunk instead.
        if event_type == "response.function_call_arguments.delta" and not (
            isinstance(parsed_chunk, dict) and parsed_chunk.get("delta")
        ):
            return ModelResponseStream(
                choices=[StreamingChoices(index=0, delta=Delta(), finish_reason=None)]
            )

        # Terminal events may carry "output": null, which upstream iterates.
        if (
            event_type
            in (
                "response.completed",
                "response.incomplete",
                "response.failed",
            )
            and isinstance(parsed_chunk, dict)
            and isinstance(parsed_chunk.get("response"), dict)
            and parsed_chunk["response"].get("output") is None
        ):
            parsed_chunk["response"]["output"] = []
            chunk = parsed_chunk

        # For all other event types, use the original upstream chunk_parser
        return _original_responses_chunk_parser(self, chunk)

    _patched_responses_chunk_parser.__name__ = "_patched_responses_chunk_parser"
    OpenAiResponsesToChatCompletionStreamIterator.chunk_parser = (
        _patched_responses_chunk_parser
    )


def _patch_openai_responses_transform_response() -> None:
    """
    Patches LiteLLMResponsesTransformationHandler.transform_response so a
    non-streaming reply carries the summaries of every reasoning item before
    it, joined with blank lines. Upstream keeps only the last reasoning item's
    summary, joined with spaces, so a reply whose last reasoning item has an
    empty summary loses all of its reasoning text.
    """
    original_transform_response = (
        LiteLLMResponsesTransformationHandler.transform_response
    )

    if (
        getattr(  # ods: ignore[getattr]
            original_transform_response,
            "__name__",
            "",
        )
        == "_patched_transform_response"
    ):
        return

    def _patched_transform_response(
        self: Any,
        model: str,
        raw_response: Any,
        model_response: Any,
        logging_obj: Any,
        request_data: dict,
        messages: List[Any],
        optional_params: dict,
        litellm_params: dict,
        encoding: Any,
        api_key: Optional[str] = None,
        json_mode: Optional[bool] = None,
    ) -> Any:
        from litellm.types.llms.openai import ResponsesAPIResponse
        from litellm.types.utils import Choices, ModelResponse
        from openai.types.responses import ResponseOutputMessage
        from openai.types.responses.response_reasoning_item import ResponseReasoningItem

        result = original_transform_response(
            self,
            model,
            raw_response,
            model_response,
            logging_obj,
            request_data,
            messages,
            optional_params,
            litellm_params,
            encoding,
            api_key,
            json_mode,
        )

        if (
            not isinstance(raw_response, ResponsesAPIResponse)
            or not raw_response.output
        ):
            return result

        # Upstream makes one choice per message content part, then one choice
        # for all tool calls. Each takes the reasoning since the previous choice.
        message_segments: list[list[str]] = []
        pending: list[str] = []
        for item in raw_response.output:
            if isinstance(item, ResponseReasoningItem):
                pending.extend(
                    summary_item.text
                    for summary_item in item.summary
                    if summary_item.text
                )
            elif isinstance(item, ResponseOutputMessage):
                for _ in item.content:
                    message_segments.append(pending)
                    pending = []

        if not isinstance(result, ModelResponse):
            return result
        for choice in result.choices:
            if not isinstance(choice, Choices):
                continue
            message = choice.message
            if message.tool_calls or not message_segments:
                texts = pending
            else:
                texts = message_segments.pop(0)
            if texts:
                message.reasoning_content = "\n\n".join(texts)

        return result

    _patched_transform_response.__name__ = "_patched_transform_response"
    LiteLLMResponsesTransformationHandler.transform_response = (
        _patched_transform_response
    )


def _patch_openai_responses_should_fake_stream() -> None:
    """
    Patches OpenAIResponsesAPIConfig.should_fake_stream so a registry miss
    (e.g. a gateway model alias or Azure custom deployment) streams natively
    instead of buffering the generation. Models explicitly marked
    supports_native_streaming=False (e.g. o1-pro) keep the fake stream — a
    native stream request would be rejected upstream.
    AzureOpenAIResponsesAPIConfig inherits this patch.
    """
    from litellm.llms.openai.responses.transformation import OpenAIResponsesAPIConfig

    if (
        getattr(  # ods: ignore[getattr]
            OpenAIResponsesAPIConfig.should_fake_stream, "__name__", ""
        )
        == "_patched_openai_should_fake_stream"
    ):
        return

    def _patched_openai_should_fake_stream(
        self: Any,  # noqa: ARG001
        model: Optional[str],
        stream: Optional[bool],
        custom_llm_provider: Optional[str] = None,
    ) -> bool:
        import litellm

        if stream is not True or model is None:
            return False
        try:
            model_info = litellm.get_model_info(
                model=model, custom_llm_provider=custom_llm_provider
            )
        except Exception:
            # Registry miss (e.g. gateway alias): assume native streaming.
            return False
        return model_info.get("supports_native_streaming") is False

    _patched_openai_should_fake_stream.__name__ = "_patched_openai_should_fake_stream"
    OpenAIResponsesAPIConfig.should_fake_stream = _patched_openai_should_fake_stream


def _patch_responses_api_usage_format() -> None:
    """
    Patches ResponsesAPIResponse.model_construct to properly transform usage data
    from chat completion format to Responses API format.

    LiteLLM uses model_construct as a fallback in multiple places when ResponsesAPIResponse
    validation fails. This bypasses the usage validator, allowing usage data in chat
    completion format (completion_tokens, prompt_tokens) to be stored instead of Responses
    API format (input_tokens, output_tokens), causing Pydantic serialization warnings.

    This patch wraps model_construct to transform usage before construction, ensuring
    the correct type regardless of which code path calls model_construct.

    Affected locations in LiteLLM v1.93.0:
    - litellm/llms/openai/responses/transformation.py (lines 268, 635)
    - litellm/llms/chatgpt/responses/transformation.py (line 212)
    - litellm/llms/manus/responses/transformation.py (lines 223, 311)
    - litellm/llms/volcengine/responses/transformation.py (line 262)
    - litellm/completion_extras/litellm_responses_transformation/handler.py (line 57)
    """
    from litellm.types.llms.openai import ResponseAPIUsage, ResponsesAPIResponse

    original_model_construct = ResponsesAPIResponse.model_construct

    if getattr(original_model_construct, "_is_patched", False):  # ods: ignore[getattr]
        return

    @classmethod
    def _patched_model_construct(
        cls: Any,
        _fields_set: Optional[set[str]] = None,
        **values: Any,
    ) -> "ResponsesAPIResponse":
        """
        Patched model_construct that ensures usage is a ResponseAPIUsage object.
        """
        # Transform usage if present and not already the correct type
        if "usage" in values and values["usage"] is not None:
            usage = values["usage"]
            if not isinstance(usage, ResponseAPIUsage):
                if isinstance(usage, dict):
                    values = dict(values)  # Don't mutate original
                    # Check if it's in chat completion format
                    if "prompt_tokens" in usage or "completion_tokens" in usage:
                        # Transform from chat completion format
                        values["usage"] = ResponseAPIUsage(
                            input_tokens=usage.get("prompt_tokens", 0),
                            output_tokens=usage.get("completion_tokens", 0),
                            total_tokens=usage.get("total_tokens", 0),
                        )
                    elif "input_tokens" in usage or "output_tokens" in usage:
                        # Already in Responses API format, just convert to proper type.
                        # List every field explicitly so a new field added upstream
                        # surfaces here (and in the audit header) instead of being
                        # silently dropped or silently absorbed.
                        values["usage"] = ResponseAPIUsage(
                            input_tokens=usage.get("input_tokens", 0),
                            input_tokens_details=usage.get("input_tokens_details"),
                            output_tokens=usage.get("output_tokens", 0),
                            output_tokens_details=usage.get("output_tokens_details"),
                            total_tokens=usage.get("total_tokens", 0),
                            cost=usage.get("cost"),
                        )

        # Call original model_construct (need to call it as unbound method)
        return original_model_construct.__func__(cls, _fields_set, **values)

    _patched_model_construct._is_patched = True  # ty: ignore[unresolved-attribute]
    ResponsesAPIResponse.model_construct = (  # ty: ignore[invalid-assignment]
        _patched_model_construct
    )


def _patch_logging_assembled_streaming_response() -> None:
    """
    Patches LiteLLMLoggingObj._get_assembled_streaming_response to create a deep copy
    of the ResponsesAPIResponse before modifying its usage field.

    The original code transforms usage to chat completion format and sets it as a dict
    directly on the ResponsesAPIResponse.usage field. This mutates the original object,
    causing Pydantic serialization warnings when model_dump() is called later because
    the usage field contains a dict instead of the expected ResponseAPIUsage type.

    This patch creates a copy of the response before modification, preserving the
    original object with its proper ResponseAPIUsage type.
    """
    from litellm.litellm_core_utils.litellm_logging import Logging as LiteLLMLoggingObj
    from litellm.responses.utils import ResponseAPILoggingUtils
    from litellm.types.llms.openai import (
        ResponseAPIUsage,
        ResponseCompletedEvent,
        ResponseFailedEvent,
        ResponseIncompleteEvent,
        ResponsesAPIResponse,
    )
    from litellm.types.utils import ModelResponse, TextCompletionResponse

    original_method = LiteLLMLoggingObj._get_assembled_streaming_response

    if getattr(original_method, "_is_patched", False):  # ods: ignore[getattr]
        return

    def _patched_get_assembled_streaming_response(
        self: Any,
        result: Any,
        start_time: Any,  # noqa: ARG001
        end_time: Any,  # noqa: ARG001
        is_async: bool,  # noqa: ARG001
        streaming_chunks: List[Any],  # noqa: ARG001
    ) -> Any:
        """
        Patched version that creates a copy before modifying usage.

        The original LiteLLM code transforms usage to chat completion format and
        sets it directly as a dict, which causes Pydantic serialization warnings.
        This patch uses model_construct to rebuild the response with the transformed
        usage, ensuring proper typing.
        """
        if self.stream is not True:
            return None
        if isinstance(result, ModelResponse):
            return result
        elif isinstance(result, TextCompletionResponse):
            return result
        elif isinstance(
            result,
            (ResponseCompletedEvent, ResponseIncompleteEvent, ResponseFailedEvent),
        ):
            # result.response stays a plain dict when the payload failed
            # litellm's strict validation; handle both shapes.
            original_response = result.response
            if isinstance(original_response, dict):
                response_data = dict(original_response)
                raw_usage = original_response.get("usage")
                usage: ResponseAPIUsage | None = (
                    ResponseAPIUsage.model_construct(**raw_usage)
                    if isinstance(raw_usage, dict) and "input_tokens" in raw_usage
                    else None
                )
            else:
                response_data = original_response.model_dump()
                usage = (
                    original_response.usage
                    if isinstance(original_response.usage, ResponseAPIUsage)
                    else None
                )

            # Transform usage if present
            if usage is not None:
                transformed_usage = (
                    ResponseAPILoggingUtils._transform_response_api_usage_to_chat_usage(
                        usage
                    )
                )
                # Put the transformed usage (in chat completion format) into response_data
                # Our patched model_construct will convert it back to ResponseAPIUsage
                response_data["usage"] = (
                    transformed_usage.model_dump()
                    if hasattr(transformed_usage, "model_dump")
                    else dict(transformed_usage)
                )

            # Rebuild using model_construct - our patch ensures usage is properly typed
            response_copy = ResponsesAPIResponse.model_construct(**response_data)

            # Copy hidden params
            if hasattr(original_response, "_hidden_params"):
                response_copy._hidden_params = dict(original_response._hidden_params)

            return response_copy
        else:
            return None

    _patched_get_assembled_streaming_response._is_patched = (  # ty: ignore[unresolved-attribute]
        True
    )
    LiteLLMLoggingObj._get_assembled_streaming_response = (
        _patched_get_assembled_streaming_response
    )


def _patch_responses_api_bridge_check() -> None:
    """
    Patches litellm.main.responses_api_bridge_check to honor an explicit
    "responses/" model prefix unconditionally.

    Upstream only bridges when its registry doesn't recognize the model, so
    gateway ids like "anthropic/claude-haiku-4-5" (valid provider prefix +
    registry-known tail) skip the bridge and hit /chat/completions with the
    prefix still attached. The prefix is only ever set deliberately, so it
    always wins; the remainder passes through as the literal model id.
    """
    import litellm.main as litellm_main

    if (
        getattr(  # ods: ignore[getattr]
            litellm_main.responses_api_bridge_check, "__name__", ""
        )
        == "_patched_responses_api_bridge_check"
    ):
        return

    original_bridge_check = litellm_main.responses_api_bridge_check

    def _patched_responses_api_bridge_check(
        model: str,
        custom_llm_provider: str,
        web_search_options: Optional[Any] = None,
        tools: Optional[list[Any]] = None,
        reasoning_effort: Optional[Any] = None,
        reasoning_summary: Optional[Any] = None,
        api_base: Optional[str] = None,
    ) -> tuple[dict, str]:
        if model.startswith("responses/"):
            return {"mode": "responses"}, model.removeprefix("responses/")
        return original_bridge_check(
            model=model,
            custom_llm_provider=custom_llm_provider,
            web_search_options=web_search_options,
            tools=tools,
            reasoning_effort=reasoning_effort,
            reasoning_summary=reasoning_summary,
            api_base=api_base,
        )

    _patched_responses_api_bridge_check.__name__ = "_patched_responses_api_bridge_check"
    litellm_main.responses_api_bridge_check = (  # ty: ignore[invalid-assignment]
        _patched_responses_api_bridge_check
    )


# The thinking types that turn up-front thinking off: disabled everywhere it is
# accepted, between_tools on Sonnet 5.5, which rejects disabled.
def _requested_thinking(optional_params: dict) -> dict | None:
    thinking = optional_params.get("thinking")
    return thinking if isinstance(thinking, dict) else None


def _patch_anthropic_keeps_requested_thinking() -> None:
    """
    Patches the two Anthropic request transforms to keep the requested
    thinking param on a turn whose history carries tool calls with no
    thinking blocks.

    Upstream drops the param there to avoid "Expected thinking or
    redacted_thinking, but found tool_use". The Anthropic API accepts that
    history on every current Claude model, and Onyx sends it only when the
    model chose not to think or a replayed block's prefix changed. Dropping
    the param instead turns thinking off for the rest of the session, or on
    the Claude 5 line resets it to the model's default effort.

    Bedrock Converse carries its own copy of the same check, and puts thinking
    under additionalModelRequestFields rather than at the top level, so it
    needs its own wrapper.
    """
    import litellm.main as litellm_main
    from litellm.llms.anthropic.chat.transformation import AnthropicConfig
    from litellm.llms.bedrock.chat.converse_transformation import AmazonConverseConfig

    if (
        getattr(  # ods: ignore[getattr]
            litellm_main.get_optional_params, "__name__", ""
        )
        != "_patched_get_optional_params"
    ):
        original_get_optional_params = litellm_main.get_optional_params

        def _patched_get_optional_params(**kwargs: Any) -> dict:
            # Upstream maps an Anthropic request's params by the model name it
            # receives, and ignores base_model there. An aliased deployment
            # names the model behind it as base_model, so the params follow
            # that model.
            base_model = kwargs.get("base_model")
            if (
                kwargs.get("custom_llm_provider") == "anthropic"
                and isinstance(base_model, str)
                and base_model
            ):
                kwargs["model"] = base_model
            return original_get_optional_params(**kwargs)

        _patched_get_optional_params.__name__ = "_patched_get_optional_params"
        litellm_main.get_optional_params = (  # ty: ignore[invalid-assignment]
            _patched_get_optional_params
        )

    if (
        AnthropicConfig.map_openai_params.__name__
        != "_patched_anthropic_map_openai_params"
    ):
        original_map_openai_params = AnthropicConfig.map_openai_params

        def _patched_anthropic_map_openai_params(
            self: Any,
            non_default_params: dict,
            optional_params: dict,
            model: str,
            drop_params: bool,
        ) -> dict:
            # Upstream rewrites adaptive thinking to a fixed budget for a model
            # name it does not know, such as an aliased deployment. Onyx picks
            # the thinking shape from the model behind the name.
            mapped = original_map_openai_params(
                self, non_default_params, optional_params, model, drop_params
            )
            thinking = _requested_thinking(non_default_params)
            if thinking is not None and mapped.get("thinking") != thinking:
                mapped["thinking"] = thinking
                # The rewrite also sized max_tokens for its budget.
                if (
                    "max_tokens" not in non_default_params
                    and "max_completion_tokens" not in non_default_params
                ):
                    mapped.pop("max_tokens", None)
                    self.update_optional_params_with_thinking_tokens(
                        non_default_params, mapped
                    )
            return mapped

        _patched_anthropic_map_openai_params.__name__ = (
            "_patched_anthropic_map_openai_params"
        )
        AnthropicConfig.map_openai_params = _patched_anthropic_map_openai_params

    if (
        AnthropicConfig.transform_request.__name__
        != "_patched_anthropic_transform_request"
    ):
        original_transform_request = AnthropicConfig.transform_request

        def _patched_anthropic_transform_request(
            self: Any,
            model: str,
            messages: list[Any],
            optional_params: dict,
            litellm_params: dict,
            headers: dict,
        ) -> dict:
            thinking = _requested_thinking(optional_params)
            # Upstream also drops output_config for a model name it does not
            # know, such as an aliased deployment. Onyx sends it only for a
            # model whose identity takes an effort.
            output_config = optional_params.get("output_config")
            # Upstream sets defaults (max_tokens) and checks params by the
            # model name it receives. An aliased deployment names the model
            # behind it as base_model, so those follow that model, and the
            # request still names the deployment.
            base_model = litellm_params.get("base_model")
            body = original_transform_request(
                self,
                base_model if isinstance(base_model, str) and base_model else model,
                messages,
                optional_params,
                litellm_params,
                headers,
            )
            if "model" in body:
                body["model"] = model
            if thinking is not None and "thinking" not in body:
                body["thinking"] = thinking
            if isinstance(output_config, dict) and "output_config" not in body:
                body["output_config"] = output_config
            return body

        _patched_anthropic_transform_request.__name__ = (
            "_patched_anthropic_transform_request"
        )
        AnthropicConfig.transform_request = _patched_anthropic_transform_request

    if (
        AmazonConverseConfig._transform_request_helper.__name__
        != "_patched_converse_transform_request_helper"
    ):
        original_request_helper = AmazonConverseConfig._transform_request_helper

        def _patched_converse_transform_request_helper(
            self: Any,
            model: str,
            system_content_blocks: list[Any],
            optional_params: dict,
            messages: Optional[list[Any]] = None,
            headers: Optional[dict] = None,
            drop_params: bool = False,
            litellm_params: Optional[Mapping[str, object]] = None,
        ) -> Any:
            thinking = _requested_thinking(optional_params)
            data = original_request_helper(
                self,
                model=model,
                system_content_blocks=system_content_blocks,
                optional_params=optional_params,
                messages=messages,
                headers=headers,
                drop_params=drop_params,
                litellm_params=litellm_params,
            )
            if thinking is not None:
                fields = data.get("additionalModelRequestFields") or {}
                fields.setdefault("thinking", thinking)
                data["additionalModelRequestFields"] = fields
            return data

        _patched_converse_transform_request_helper.__name__ = (
            "_patched_converse_transform_request_helper"
        )
        AmazonConverseConfig._transform_request_helper = (
            _patched_converse_transform_request_helper
        )


_original_openrouter_chunk_parser = (
    OpenRouterChatCompletionStreamingHandler.chunk_parser
)


def _patch_openrouter_routed_model() -> None:
    if (
        OpenRouterChatCompletionStreamingHandler.chunk_parser.__name__
        == "_patched_openrouter_chunk_parser"
    ):
        return

    def _patched_openrouter_chunk_parser(self: Any, chunk: dict) -> ModelResponseStream:
        response: ModelResponseStream = _original_openrouter_chunk_parser(self, chunk)
        served_model: Any = chunk.get("model")
        if isinstance(served_model, str) and served_model:
            fields: dict[str, Any] = dict(response.provider_specific_fields or {})
            fields["routed_model"] = served_model
            response.provider_specific_fields = fields
        return response

    OpenRouterChatCompletionStreamingHandler.chunk_parser = (  # type: ignore[method-assign]
        _patched_openrouter_chunk_parser
    )


_GEMINI_PRE_3_PATTERN = re.compile(
    r"^gemini-(?:[12](?:\.\d+)?|exp|(?:pro|flash)(?!-(?:lite-)?latest$))(?:-|$)"
)


def _is_gemini_3_or_newer(model: str) -> bool:
    model_name = model.split("/")[-1].lower()
    if not model_name.startswith("gemini-"):
        return False
    return _GEMINI_PRE_3_PATTERN.match(model_name) is None


def _gemini_major_version(model: str) -> int | None:
    match = re.match(r"gemini-(\d+)", model.split("/")[-1].lower())
    return int(match.group(1)) if match else None


def _patch_vertex_gemini_newer_models() -> None:
    from litellm.llms.vertex_ai.gemini.vertex_and_google_ai_studio_gemini import (
        VertexGeminiConfig,
    )

    if (
        VertexGeminiConfig.get_supported_openai_params.__name__
        == "_patched_gemini_get_supported_openai_params"
    ):
        return

    original_get_supported_openai_params = (
        VertexGeminiConfig.get_supported_openai_params
    )
    original_process_candidates = VertexGeminiConfig._process_candidates
    original_map_thinking_level = (
        VertexGeminiConfig._map_reasoning_effort_to_thinking_level
    )

    def _patched_gemini_get_supported_openai_params(self: Any, model: str) -> list[str]:
        params: list[str] = original_get_supported_openai_params(self, model)
        if _is_gemini_3_or_newer(model):
            params += [p for p in ("reasoning_effort", "thinking") if p not in params]
        return params

    def _patched_gemini_process_candidates(
        _candidates: list[Candidates],
        model_response: ModelResponse | ModelResponseStream,
        standard_optional_params: dict[str, Any],
        cumulative_tool_call_index: int = 0,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[Any], list[Any], int]:
        grounding_metadata: list[dict[str, Any]] = []
        url_context_metadata: list[dict[str, Any]] = []
        safety_ratings: list[Any] = []
        citation_metadata: list[Any] = []
        # One call per candidate: upstream shares message state across candidates.
        for idx, candidate in enumerate(_candidates):
            if "content" not in candidate and "finishReason" in candidate:
                candidate = cast(
                    Candidates, {**candidate, "content": {"role": "model", "parts": []}}
                )
            candidate = cast(Candidates, {"index": idx, **candidate})
            (
                grounding,
                url_context,
                safety,
                citations,
                cumulative_tool_call_index,
            ) = original_process_candidates(
                [candidate],
                model_response,
                standard_optional_params,
                cumulative_tool_call_index,
            )
            grounding_metadata.extend(grounding)
            url_context_metadata.extend(url_context)
            safety_ratings.extend(safety)
            citation_metadata.extend(citations)
        return (
            grounding_metadata,
            url_context_metadata,
            safety_ratings,
            citation_metadata,
            cumulative_tool_call_index,
        )

    def _patched_gemini_map_thinking_level(
        reasoning_effort: str, model: Optional[str] = None
    ) -> GeminiThinkingConfig:
        config = original_map_thinking_level(reasoning_effort, model)
        if reasoning_effort == "medium" and model:
            major = _gemini_major_version(model)
            if (major is not None and major >= 4) or (
                major is None and _is_gemini_3_or_newer(model)
            ):
                config["thinkingLevel"] = "medium"
        return config

    VertexGeminiConfig._is_gemini_3_or_newer = staticmethod(_is_gemini_3_or_newer)  # ty: ignore[invalid-assignment]
    VertexGeminiConfig.get_supported_openai_params = (  # type: ignore[method-assign]
        _patched_gemini_get_supported_openai_params
    )
    VertexGeminiConfig._map_reasoning_effort_to_thinking_level = staticmethod(  # ty: ignore[invalid-assignment]
        _patched_gemini_map_thinking_level
    )
    VertexGeminiConfig._process_candidates = staticmethod(  # ty: ignore[invalid-assignment]
        _patched_gemini_process_candidates
    )


_original_convert_content_to_responses_format = (
    LiteLLMResponsesTransformationHandler._convert_content_to_responses_format
)
_BREAKPOINT_KEY = "prompt_cache_breakpoint"


def _patch_responses_bridge_keeps_breakpoints() -> None:
    if (
        LiteLLMResponsesTransformationHandler._convert_content_to_responses_format.__name__
        == "_patched_convert_content_to_responses_format"
    ):
        return

    def _patched_convert_content_to_responses_format(
        self: Any, content: Any, role: str
    ) -> list[dict[str, object]]:
        if role != "user" or not isinstance(content, list):
            return _original_convert_content_to_responses_format(self, content, role)
        # Each part converts on its own, so converting part by part keeps the order.
        result: list[dict[str, object]] = []
        for part in content:
            converted = _original_convert_content_to_responses_format(
                self, [part], role
            )
            marker = part.get(_BREAKPOINT_KEY) if isinstance(part, dict) else None
            if marker is not None and len(converted) == 1:
                converted = [{**converted[0], _BREAKPOINT_KEY: marker}]
            result.extend(converted)
        return result

    LiteLLMResponsesTransformationHandler._convert_content_to_responses_format = (  # type: ignore[method-assign]
        _patched_convert_content_to_responses_format
    )


def _patch_anthropic_thinking_start() -> None:
    """LiteLLM drops the empty opening block. Claude can batch all summary
    text with the signature, seconds after it starts thinking."""
    from litellm.llms.anthropic.chat.handler import ModelResponseIterator

    original = ModelResponseIterator.chunk_parser
    if original.__name__ == "_anthropic_chunk_parser":
        return

    def _anthropic_chunk_parser(
        self: ModelResponseIterator, chunk: dict
    ) -> ModelResponseStream:
        response = original(self, chunk)
        if (
            chunk.get("type") == "content_block_start"
            and chunk["content_block"]["type"] == "thinking"
        ):
            delta = response.choices[0].delta
            delta.provider_specific_fields = {
                **(delta.provider_specific_fields or {}),
                "thinking_started": True,
            }
        return response

    ModelResponseIterator.chunk_parser = _anthropic_chunk_parser  # type: ignore[method-assign]


def _patch_anthropic_eager_input_streaming() -> None:
    from litellm.llms.anthropic.chat.transformation import AnthropicConfig

    if (
        AnthropicConfig._map_tool_helper.__name__
        == "_patched_anthropic_map_tool_helper"
    ):
        return
    original_map_tool_helper = AnthropicConfig._map_tool_helper

    def _patched_anthropic_map_tool_helper(self: Any, tool: Any) -> Any:
        mapped, mcp_server = original_map_tool_helper(self, tool)
        if (
            mapped is not None
            and mapped.get("type") == "custom"
            and tool.get("eager_input_streaming") is True
        ):
            cast(dict[str, Any], mapped)["eager_input_streaming"] = True
        return mapped, mcp_server

    AnthropicConfig._map_tool_helper = _patched_anthropic_map_tool_helper  # type: ignore[method-assign]


def apply_monkey_patches() -> None:
    """
    Apply all necessary monkey patches to LiteLLM for compatibility.

    This includes:
    - Patching OllamaChatCompletionResponseIterator.chunk_parser for streaming content
    - Patching chunk_parser for reasoning summary newline insertion between sections
    - Patching LiteLLMResponsesTransformationHandler.transform_response for non-streaming responses
    - Patching OpenAIResponsesAPIConfig.should_fake_stream (Azure inherits) to stream
      natively on registry misses
    - Patching ResponsesAPIResponse.model_construct to fix usage format in all code paths
    - Patching Logging._get_assembled_streaming_response to avoid mutating original response
    - Patching responses_api_bridge_check to always honor an explicit responses/ prefix
    - Patching the Anthropic param mapping and transform to keep requested thinking
      and to judge an aliased deployment by its base_model
    - Patching OpenRouterChatCompletionStreamingHandler.chunk_parser to keep the served model
    - Patching VertexGeminiConfig for Gemini 4+ thinking and content-less candidates
    - Patching the responses bridge to keep cache breakpoints on user text parts
    - Preserving the Anthropic thinking block start before summary text arrives
    - Patching the Anthropic tool mapping to keep `eager_input_streaming`
    """
    _patch_ollama_chunk_parser()
    _patch_responses_reasoning_summary_newlines()
    _patch_openai_responses_transform_response()
    _patch_openai_responses_should_fake_stream()
    _patch_responses_api_usage_format()
    _patch_logging_assembled_streaming_response()
    _patch_responses_api_bridge_check()
    _patch_anthropic_keeps_requested_thinking()
    _patch_openrouter_routed_model()
    _patch_vertex_gemini_newer_models()
    _patch_responses_bridge_keeps_breakpoints()
    _patch_anthropic_thinking_start()
    _patch_anthropic_eager_input_streaming()
