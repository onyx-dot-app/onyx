"""LLM interface, public settings, and provider configuration."""

import abc
from collections.abc import Generator

from pydantic import BaseModel, ConfigDict, Field, JsonValue

from onyx.llm.cancellation import CancellationSignal
from onyx.llm.custom_config_mapping import map_custom_config_to_model_kwargs
from onyx.llm.model_capabilities import (
    ToolFamily,
    is_claude_model,
    model_identity_names,
    tool_results_take_images,
)
from onyx.llm.models import (
    AssistantMessage,
    GenerationEvent,
    GenerationRequest,
    ReasoningEffort,
)
from onyx.tracing.flows import LLMFlow
from onyx.tracing.framework.traces import TraceContentMode


class LLMUserIdentity(BaseModel):
    user_id: str | None = None
    session_id: str | None = None


class GenerationContext(BaseModel):
    """Call policy shared by the provider request and its tracing span."""

    model_config = ConfigDict(arbitrary_types_allowed=True, extra="forbid")

    cancellation: CancellationSignal | None = None
    # Streaming idle reads only; invoke uses its total deadline.
    stall_timeout_s: int | None = Field(default=None, gt=0)
    # Invoke defaults to LLM_INVOKE_TIMEOUT_S; streams have no default deadline.
    total_timeout_s: float | None = Field(default=None, gt=0)
    user_identity: LLMUserIdentity | None = None
    flow: LLMFlow | None = None
    content_mode: TraceContentMode | None = None


class LlmRequestPolicy(BaseModel):
    """Per-request policy an LLM call must carry (e.g. incognito retention
    suppression). Merged after every other source so nothing overrides it."""

    headers: dict[str, str] = {}
    model_kwargs: dict[str, JsonValue] = {}


class LLMConfig(BaseModel):
    """Provider settings and resolved capabilities, including credentials."""

    model_provider: str
    model_name: str
    temperature: float
    api_key: str | None = None
    api_base: str | None = None
    api_version: str | None = None
    deployment_name: str | None = None
    # The model behind an aliased deployment; its identity when set.
    base_model: str | None = None
    custom_config: dict[str, str] | None = None
    max_input_tokens: int
    supports_images: bool | None = None
    supports_tools: bool = True
    # Here rather than in the chat loop, so every invoke path gets it.
    reasoning_effort_default: ReasoningEffort | None = None
    reasoning_effort_user_default: ReasoningEffort | None = None
    reasoning_effort_max: ReasoningEffort | None = None
    supports_reasoning: bool = False
    model_configuration_id: int | None = None
    # The chat opted in to prompts above the model's first long-context price
    # tier. Without it, compaction keeps requests below that tier.
    long_context: bool = False
    model_config = ConfigDict(protected_namespaces=())

    @property
    def endpoint(self) -> str | None:
        """The API base that requests go to: `api_base`, or the one that
        `custom_config` sets when it is unset, as at dispatch."""
        if self.api_base:
            return self.api_base
        endpoint = map_custom_config_to_model_kwargs(
            self.model_provider, self.custom_config, self.api_key, None
        ).model_kwargs.get("api_base")
        return endpoint if isinstance(endpoint, str) else None

    @property
    def catalog_model(self) -> str:
        """The name the model catalog prices this model by: the model behind
        an aliased deployment, else the model name (model_identity_names)."""
        return model_identity_names(
            self.model_name, self.deployment_name, self.base_model
        )[0]

    @property
    def tool_family(self) -> ToolFamily:
        """The tool shapes that this model gets."""
        return (
            ToolFamily.CLAUDE
            if is_claude_model(
                model_identity_names(
                    self.model_name, self.deployment_name, self.base_model
                )
            )
            else ToolFamily.OPENAI
        )

    @property
    def tool_results_take_images(self) -> bool:
        """Whether the request route takes images inside a tool result."""
        return tool_results_take_images(
            self.model_provider,
            self.model_name,
            self.deployment_name,
            self.custom_config,
        )


class LLM(abc.ABC):
    """Generate assistant messages from shared messages and tool definitions."""

    # The chat's long-context opt-in (`LLMConfig.long_context`), which chat
    # sets on the model it selects for a turn.
    long_context: bool = False

    @property
    @abc.abstractmethod
    def config(self) -> LLMConfig:
        raise NotImplementedError

    @abc.abstractmethod
    def redact_error(self, text: str) -> str: ...

    @abc.abstractmethod
    def invoke(
        self, request: GenerationRequest, context: GenerationContext | None = None
    ) -> AssistantMessage:
        """Return one complete response, or raise ``LLMTimeoutError`` when its deadline is checked.

        ``context.total_timeout_s`` defaults to ``LLM_INVOKE_TIMEOUT_S``. The
        timeout is always finite because our Celery pools disable Celery's own
        time limits. Provider reads can delay deadline checks.
        The call records its own generation span; set ``context.flow`` to tag it.
        """
        raise NotImplementedError

    @abc.abstractmethod
    def stream(
        self, request: GenerationRequest, context: GenerationContext | None = None
    ) -> Generator[GenerationEvent, None, None]:
        """Yield content updates followed by generation status and usage.

        Apply events to a caller-owned message; lifecycle events contain no
        content.
        ``context.stall_timeout_s`` bounds the gap between provider chunks and
        defaults to ``LLM_SOCKET_READ_TIMEOUT``. A stream has no total deadline by default:
        its consumer sees progress and owns the end-to-end deadline, and some
        runs (deep research reports) take many minutes. Close the generator
        when stopping early to release provider resources. The call records its
        own generation span; set ``context.flow`` to tag it.
        """
        raise NotImplementedError
