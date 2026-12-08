"""The Auto Approve Model: it decides if a call of an Auto action can run
without the user's approval.

The model gets the call as untrusted data and answers `safe` or
`requires_input` with a short reason. Each failure (no model, an error, a
timeout or an answer that does not parse) is `requires_input`, so the call
asks as an Ask action does. The run's thread waits for the answer; the caller
holds no database session during the call.
"""

import json
from collections.abc import Callable
from enum import Enum

from pydantic import BaseModel, ConfigDict, JsonValue

from onyx.llm.interfaces import LLM, GenerationContext
from onyx.llm.models import (
    GenerationOptions,
    GenerationRequest,
    ReasoningEffort,
    SystemMessage,
    UserMessage,
)
from onyx.prompts.auto_approval import AUTO_APPROVAL_SYSTEM_PROMPT
from onyx.tracing.flows import LLMFlow
from onyx.utils.logger import setup_logger
from onyx.utils.text_processing import parse_llm_json_response

logger = setup_logger()

# The run waits for the model, so a slow model asks the user instead.
AUTO_APPROVAL_TIMEOUT_S = 20.0
# The card shows the reason; a longer one is cut.
AUTO_APPROVAL_REASON_MAX_CHARS = 300

AutoApprovalLLMFactory = Callable[[], LLM | None]


class AutoApprovalVerdict(str, Enum):
    SAFE = "safe"
    REQUIRES_INPUT = "requires_input"


class AutoApprovalDecision(BaseModel):
    model_config = ConfigDict(frozen=True)

    verdict: AutoApprovalVerdict
    # The model's reason; None when the model gave no answer.
    reason: str | None = None


class AutoApprovalCall(BaseModel):
    """What the model reads of one call. Each field is untrusted."""

    model_config = ConfigDict(frozen=True)

    tool_name: str
    description: str
    read_only: bool | None
    arguments: dict[str, JsonValue]


class _ModelAnswer(BaseModel):
    verdict: AutoApprovalVerdict
    reason: str = ""


_REQUIRES_INPUT = AutoApprovalDecision(verdict=AutoApprovalVerdict.REQUIRES_INPUT)


def decide_auto_approval(
    llm_factory: AutoApprovalLLMFactory, call: AutoApprovalCall
) -> AutoApprovalDecision:
    """The model's decision on the call; `requires_input` on each failure."""
    try:
        llm = llm_factory()
    except Exception:
        # Such as a provider over its cost limit.
        logger.warning("The Auto Approve Model is not available", exc_info=True)
        return _REQUIRES_INPUT
    if llm is None:
        return _REQUIRES_INPUT
    try:
        response = llm.invoke(
            GenerationRequest(
                messages=[
                    SystemMessage(
                        content=AUTO_APPROVAL_SYSTEM_PROMPT.format(
                            max_reason_chars=AUTO_APPROVAL_REASON_MAX_CHARS
                        )
                    ),
                    # OpenAI's JSON mode needs the word "json" in the messages.
                    UserMessage(
                        content="Decide this call. The call as JSON:\n"
                        + json.dumps(call.model_dump(mode="json"), ensure_ascii=False)
                    ),
                ],
                options=GenerationOptions(
                    reasoning_effort=ReasoningEffort.LOW,
                    structured_response_format={"type": "json_object"},
                ),
            ),
            context=GenerationContext(
                flow=LLMFlow.AUTO_APPROVAL, total_timeout_s=AUTO_APPROVAL_TIMEOUT_S
            ),
        )
        parsed = parse_llm_json_response(response.text)
        if parsed is None:
            raise ValueError("The Auto Approve Model returned no JSON object")
        answer = _ModelAnswer.model_validate(parsed)
    except Exception:
        logger.warning("The Auto Approve Model gave no answer", exc_info=True)
        return _REQUIRES_INPUT
    reason = " ".join(answer.reason.split())[:AUTO_APPROVAL_REASON_MAX_CHARS]
    return AutoApprovalDecision(verdict=answer.verdict, reason=reason or None)
