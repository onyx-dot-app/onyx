from pydantic import BaseModel, ConfigDict

from onyx.configs.model_configs import (
    GEN_AI_INPUT_TOKEN_SAFETY_MARGIN,
    GEN_AI_NUM_RESERVED_OUTPUT_TOKENS,
)
from onyx.llm.interfaces import LLM
from onyx.llm.model_capabilities import (
    find_model_obj,
    get_model_map,
    model_identity_names,
)

TOKEN_COUNT_CACHE_SIZE = 1024


class TokenBudget(BaseModel):
    model_config = ConfigDict(frozen=True)

    max_output_tokens: int | None
    context_tokens: int | None
    safety_tokens: int

    def output_allowance(self, estimated_input_tokens: int) -> int | None:
        if self.max_output_tokens is None:
            return None
        if estimated_input_tokens < 0:
            raise ValueError("estimated_input_tokens must be non-negative")

        if self.context_tokens is None:
            return self.max_output_tokens

        available_output_tokens = (
            self.context_tokens - self.safety_tokens - estimated_input_tokens
        )
        if available_output_tokens < min(
            self.max_output_tokens, max(1, GEN_AI_NUM_RESERVED_OUTPUT_TOKENS)
        ):
            return None

        return min(self.max_output_tokens, available_output_tokens)


def _positive_int(value: object) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool) and value > 0:
        return value
    return None


def resolve_token_budget(llm: LLM) -> TokenBudget:
    config = llm.config
    raw_input_tokens = max(0, config.max_input_tokens)
    input_tokens = max(
        0, int(raw_input_tokens * (1 - GEN_AI_INPUT_TOKEN_SAFETY_MARGIN))
    )
    safety_tokens = raw_input_tokens - input_tokens
    model_map = get_model_map()
    for model_name in model_identity_names(
        config.model_name, config.deployment_name, config.base_model
    ):
        model_obj = (
            find_model_obj(model_map, config.model_provider, model_name, chat_only=True)
            or {}
        )
        model_input = _positive_int(model_obj.get("max_input_tokens"))
        model_output = _positive_int(model_obj.get("max_output_tokens"))
        if model_input is not None and model_output is not None:
            return TokenBudget(
                max_output_tokens=model_output,
                context_tokens=_positive_int(model_obj.get("max_context_tokens"))
                or _positive_int(model_obj.get("max_tokens", model_input)),
                safety_tokens=safety_tokens,
            )
    return TokenBudget(
        max_output_tokens=None,
        context_tokens=None,
        safety_tokens=safety_tokens,
    )
