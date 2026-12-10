"""The Auto Approve Model: it decides if a call of an Auto action can run
without the user's approval.

The Auto Approve Model is a decision model. It gets the call as untrusted data
and answers one predicate with a probability; it gives no reason. The call is
`safe` only at `AUTO_APPROVAL_MIN_SAFE_PROBABILITY` or more. Each failure (no
model, an error, a timeout or a refusal) is `requires_input`, so the call asks
as an Ask action does. The run's thread waits for the answer; the caller holds
no database session during the call.
"""

import json
from collections.abc import Callable

from onyx.chat.models import (
    AutoApprovalCall,
    AutoApprovalDecision,
    AutoApprovalVerdict,
)
from onyx.llm.decisions.client import DecisionClient
from onyx.llm.decisions.models import (
    DecisionRequest,
    PredicateAnswer,
    PredicateQuestion,
)
from onyx.prompts.auto_approval import AUTO_APPROVAL_DECISION_QUESTION
from onyx.tracing.flows import LLMFlow
from onyx.utils.logger import setup_logger

logger = setup_logger()

# The run waits for the model, so a slow model asks the user instead.
AUTO_APPROVAL_TIMEOUT_S = 20.0
# A wrong "safe" runs a call with no person, so the model must be sure.
AUTO_APPROVAL_MIN_SAFE_PROBABILITY = 0.9

AutoApprovalClientFactory = Callable[[], DecisionClient | None]


_REQUIRES_INPUT = AutoApprovalDecision(verdict=AutoApprovalVerdict.REQUIRES_INPUT)


def decide_auto_approval(
    client_factory: AutoApprovalClientFactory, call: AutoApprovalCall
) -> AutoApprovalDecision:
    """The model's decision on the call; `requires_input` on each failure."""
    try:
        client = client_factory()
    except Exception:
        # Such as a provider over its cost limit.
        logger.warning("The Auto Approve Model is not available", exc_info=True)
        return _REQUIRES_INPUT
    if client is None:
        return _REQUIRES_INPUT
    try:
        response = client.decide(
            DecisionRequest(
                input=json.dumps(call.model_dump(mode="json"), ensure_ascii=False),
                questions=[
                    PredicateQuestion(
                        name="safe", instructions=AUTO_APPROVAL_DECISION_QUESTION
                    )
                ],
            ),
            flow=LLMFlow.AUTO_APPROVAL,
        )
    except Exception:
        logger.warning("The Auto Approve Model gave no answer", exc_info=True)
        return _REQUIRES_INPUT
    answer = response.answers[0] if response.answers else None
    if (
        isinstance(answer, PredicateAnswer)
        and answer.probability >= AUTO_APPROVAL_MIN_SAFE_PROBABILITY
    ):
        return AutoApprovalDecision(verdict=AutoApprovalVerdict.SAFE)
    return _REQUIRES_INPUT
