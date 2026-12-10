"""Open and answer the questions that a chat's root agent asks the user.

A call of the question tool opens a request (`open_tool_question`), and the
call waits for its result. The request row holds what the card shows: the
call's questions. A question parks its run as an approval request does
(`onyx/chat/tool_approvals.py`): the run's checkpoint is saved and its pod is
free. The user answers on the card, or by typing a message in the chat; the
answers API saves the answer, and dispatch resumes the run on any pod
(`ChatRunStore.resume`), which gives each waiting call the result of its saved
row (`question_answer`). The user's Stop of a live turn cancels the questions
that the turn's root run waits on (`ChatRunStore.reject_waiting_inputs`), and
the store cancels the questions of a run that ends when it releases the run.

A connect request is a question that the server writes (`open_connect_request`)
for a call that needs an integration the user has not connected. Its answer
continues the run with that integration's tools.

An MCP server's form (`open_elicitation_request`) is a question that shows
the form of a tool call. Its answer goes back to the tool, which sends it to
the server (`MCPTool`).
"""

import json
from uuid import UUID, uuid4

from onyx.agents.tool_execution import UNAVAILABLE_CALL_MESSAGE
from onyx.agents.tools import (
    HumanToolAnswer,
    InputDecision,
    InputKind,
    InputMode,
    PendingToolInput,
)
from onyx.chat.models import SavedToolQuestion
from onyx.db.engine.sql_engine import get_session_with_tenant
from onyx.db.enums import QuestionAnsweredVia, QuestionOutcome
from onyx.db.question_request import create_question_request__no_commit
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.llm.models import ToolResult
from onyx.tools.tool_implementations.question.models import (
    CONNECT_QUESTION_ID,
    ConnectTarget,
    ElicitationPrompt,
    ElicitationReply,
    QuestionToolDetails,
    SavedElicitation,
    ToolQuestion,
    ToolQuestionAnswer,
    ToolQuestionOption,
)
from onyx.utils.postgres_sanitization import sanitize_string

CANCELLED_QUESTION_MESSAGE = "The user stopped the response before answering."
CONNECTED_LABEL = "Connect"
NOT_CONNECTED_LABEL = "Not now"


def open_tool_question(
    *,
    tenant_id: str,
    chat_session_id: UUID,
    response_id: int,
    tool_call_id: str,
    display_name: str,
    questions: list[ToolQuestion],
    shown: bool = False,
    elicitation: SavedElicitation | None = None,
) -> PendingToolInput:
    """Save the call's questions; the call waits for their answers. `shown`
    carries the questions on the request, for a call whose arguments do not
    hold them. The answer to an MCP server's form (`elicitation`) goes back
    to the tool."""
    question_request_id = uuid4()
    with get_session_with_tenant(tenant_id=tenant_id) as db_session:
        create_question_request__no_commit(
            db_session,
            question_request_id=question_request_id,
            chat_session_id=chat_session_id,
            chat_message_id=response_id,
            tool_call_id=tool_call_id,
            questions=[question.model_dump(mode="json") for question in questions],
            elicitation=elicitation.model_dump(mode="json")
            if elicitation is not None
            else None,
        )
        db_session.commit()
    return PendingToolInput(
        request_id=str(question_request_id),
        prompt="\n".join(question.question for question in questions),
        mode=InputMode.RESULT,
        display_name=display_name,
        display_arguments={
            "questions": [question.model_dump(mode="json") for question in questions],
            **(
                {
                    "elicitation": ElicitationPrompt(
                        server_name=elicitation.server_name,
                        message=elicitation.message,
                    ).model_dump(mode="json")
                }
                if elicitation is not None
                else {}
            ),
        }
        if shown
        else None,
        input_kind=InputKind.FORM
        if elicitation is not None
        else InputKind.CONNECT
        if any(question.connect is not None for question in questions)
        else InputKind.QUESTION,
    )


def open_connect_request(
    tool_call_id: str,
    integration_id: int,
    integration_name: str,
    needs_admin: bool,
    *,
    tenant_id: str,
    chat_session_id: UUID,
    response_id: int,
) -> PendingToolInput:
    """Ask the user to connect the integration that the call needs. The call
    waits for the answer."""
    return open_tool_question(
        tenant_id=tenant_id,
        chat_session_id=chat_session_id,
        response_id=response_id,
        tool_call_id=tool_call_id,
        display_name=integration_name,
        questions=[
            ToolQuestion(
                id=CONNECT_QUESTION_ID,
                header="Connect",
                question=f"Connect {integration_name} to continue.",
                options=[
                    ToolQuestionOption(
                        label=CONNECTED_LABEL,
                        description=f"Sign in to {integration_name}.",
                    ),
                    ToolQuestionOption(
                        label=NOT_CONNECTED_LABEL,
                        description=f"Continue without {integration_name}.",
                    ),
                ],
                connect=ConnectTarget(
                    integration_id=integration_id,
                    name=integration_name,
                    needs_admin=needs_admin,
                ),
            )
        ],
        shown=True,
    )


def open_elicitation_request(
    tool_call_id: str,
    questions: list[ToolQuestion],
    form: SavedElicitation,
    *,
    tenant_id: str,
    chat_session_id: UUID,
    response_id: int,
) -> PendingToolInput:
    """Show an MCP server's form for the call. The call waits for the answer,
    and its tool sends the answer to the server."""
    return open_tool_question(
        tenant_id=tenant_id,
        chat_session_id=chat_session_id,
        response_id=response_id,
        tool_call_id=tool_call_id,
        display_name=form.server_name,
        questions=questions,
        shown=True,
        elicitation=form,
    )


def connect_target(questions: list[ToolQuestion]) -> ConnectTarget | None:
    """The integration of a connect request, or None for the model's questions."""
    return questions[0].connect if len(questions) == 1 else None


def connected(answers: list[ToolQuestionAnswer] | None) -> bool:
    """Whether a connect request's card answer says the user connected."""
    return any(CONNECTED_LABEL in answer.option_labels for answer in answers or [])


def _connect_result(target: ConnectTarget, answers: list[ToolQuestionAnswer]) -> str:
    """What the model reads once the user answered a connect request's card."""
    if connected(answers):
        return (
            f"{target.name} is connected now, and its tools are available to "
            f"you. Continue with the user's request: call the {target.name} "
            "tools that it needs, and call again a call that failed to sign in."
        )
    return (
        f"The user chose not to connect {target.name}. Continue without it, "
        "and say what you could not do."
    )


def card_answers(
    questions: list[ToolQuestion], answers: list[ToolQuestionAnswer]
) -> list[ToolQuestionAnswer]:
    """The card's answers in question order: each question answered once,
    with its options, a note, or both. A single-select question takes at
    most one option; chosen options are kept in the question's order."""
    given = {answer.question_id: answer for answer in answers}
    if len(given) != len(answers) or set(given) != {
        question.id for question in questions
    }:
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT, "Answer each question exactly once"
        )
    ordered: list[ToolQuestionAnswer] = []
    for question in questions:
        answer = given[question.id]
        # A saved question can repeat a label; each label counts once.
        labels = list(dict.fromkeys(option.label for option in question.options))
        chosen = set(answer.option_labels)
        if (
            not (
                chosen
                or sanitize_string(answer.user_note or "").strip()
                or (answer.value or "").strip()
                or question.optional
            )
            or (answer.value is not None and question.input is None)
            or len(chosen) != len(answer.option_labels)
            or not chosen <= set(labels)
            or (len(chosen) > 1 and not question.multi_select)
        ):
            raise OnyxError(
                OnyxErrorCode.INVALID_INPUT,
                f"Answer {question.id!r} with "
                f"{'any of' if question.multi_select else 'one of'} "
                "its options or a note",
            )
        ordered.append(
            answer.model_copy(
                update={"option_labels": [label for label in labels if label in chosen]}
            )
        )
    return ordered


def question_answer(
    question_request_id: UUID, question: SavedToolQuestion | None
) -> HumanToolAnswer:
    """The result that an ended question gives the call that asked it. None
    is a question whose row was deleted with its chat or response."""
    request_id = str(question_request_id)
    if question is None:
        return HumanToolAnswer(
            request_id=request_id,
            decision=InputDecision.RESULT,
            result=ToolResult(
                content=UNAVAILABLE_CALL_MESSAGE,
                is_error=True,
                details=QuestionToolDetails(outcome=QuestionOutcome.CANCELLED),
            ),
        )
    if question.outcome is None:
        raise ValueError("A question that still waits gives no answer")
    reply: ElicitationReply | None = None
    if (
        question.elicitation is not None
        and question.outcome == QuestionOutcome.DECLINED
    ):
        reply = ElicitationReply(form=question.elicitation, action="decline")
    elif (
        question.elicitation is not None
        and question.answered_via == QuestionAnsweredVia.CARD
    ):
        reply = ElicitationReply(
            form=question.elicitation, action="accept", answers=question.answers or []
        )
    if question.outcome == QuestionOutcome.CANCELLED:
        content = CANCELLED_QUESTION_MESSAGE
    elif question.answered_via == QuestionAnsweredVia.MESSAGE:
        content = question.message or ""
    elif question.outcome == QuestionOutcome.DECLINED:
        content = "The user declined."
    elif (target := connect_target(question.questions)) is not None:
        content = _connect_result(target, question.answers or [])
    else:
        content = json.dumps(
            {
                "answers": {
                    answer.question_id: {
                        "answers": [
                            *answer.option_labels,
                            *(
                                [f"user_note: {answer.user_note}"]
                                if answer.user_note
                                else []
                            ),
                        ]
                    }
                    for answer in question.answers or []
                }
            },
            ensure_ascii=False,
        )
    return HumanToolAnswer(
        request_id=request_id,
        decision=InputDecision.RESULT,
        result=ToolResult(
            content=content,
            details=QuestionToolDetails(
                outcome=question.outcome,
                answered_via=question.answered_via,
                answers=question.answers,
                message=question.message,
                elicitation=reply,
            ),
        ),
    )
