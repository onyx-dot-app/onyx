"""The remember planner: one model call that turns new information from a
chat into memory changes, in the plan shape of the daily memory pass. The
`bio` function runs it once per call (memory/bio_tool.py)."""

from pydantic import ValidationError

from onyx.llm.interfaces import LLM, GenerationContext
from onyx.llm.models import (
    GenerationOptions,
    GenerationRequest,
    ReasoningEffort,
    SystemMessage,
    UserMessage,
)
from onyx.prompts.memory_dreaming import REMEMBER_SYSTEM_PROMPT, REMEMBER_USER_PROMPT
from onyx.secondary_llm_flows.models import RememberPlan
from onyx.tools.models import MemoryArguments
from onyx.tracing.flows import LLMFlow
from onyx.utils.text_processing import parse_llm_json_response

REMEMBER_LLM_TIMEOUT_S = 60


class RememberPlanError(Exception):
    """The model gave no valid plan."""


def plan_memory_changes(
    new_information: str, memory: str, llm: LLM
) -> list[MemoryArguments]:
    """The changes that record `new_information` in the memory files that
    `memory` shows. Raises RememberPlanError, and the model's errors."""
    response = llm.invoke(
        GenerationRequest(
            messages=[
                SystemMessage(content=REMEMBER_SYSTEM_PROMPT),
                UserMessage(
                    content=REMEMBER_USER_PROMPT.format(
                        memory=memory, new_information=new_information
                    )
                ),
            ],
            # Bookkeeping, not reasoning: keep a frontier model's thinking
            # (and the user's wait) small.
            options=GenerationOptions(
                reasoning_effort=ReasoningEffort.LOW,
                structured_response_format={"type": "json_object"},
            ),
        ),
        context=GenerationContext(
            flow=LLMFlow.MEMORY_REMEMBER, total_timeout_s=REMEMBER_LLM_TIMEOUT_S
        ),
    )
    try:
        return RememberPlan.model_validate(
            parse_llm_json_response(response.text)
        ).commands
    except ValidationError as error:
        raise RememberPlanError("The model returned no valid plan") from error
