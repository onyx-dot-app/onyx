"""Questions that chat agents ask the user, and the user's answers."""

from collections.abc import Collection
from uuid import UUID, uuid4

from pydantic import JsonValue
from sqlalchemy import and_, func, insert, select, update
from sqlalchemy.orm import Session

from onyx.db.chat import lock_agent
from onyx.db.enums import QuestionAnsweredVia, QuestionOutcome
from onyx.db.models import ChatSession, QuestionRequest
from onyx.tools.tool_implementations.question.models import (
    NOT_CONNECTED_LABEL,
    SWITCH_LABEL,
    ToolQuestion,
    ToolQuestionOption,
)
from onyx.tools.tool_implementations.sandbox.models import BrowserTarget
from onyx.utils.postgres_sanitization import sanitize_json_like, sanitize_string

_BROWSER = QuestionRequest.questions[0]["browser_switch"].astext
HOLDS_RESPONSE = and_(
    QuestionRequest.questions[0]["connect"].astext.is_(None), _BROWSER.is_(None)
)
BROWSER_SWITCH_ACCEPTED = and_(
    _BROWSER.is_not(None),
    QuestionRequest.outcome == QuestionOutcome.ANSWERED,
    QuestionRequest.answers.contains([{"option_labels": [SWITCH_LABEL]}]),
)


def accepted_browser_switch(db_session: Session, response_id: int) -> bool:
    return (
        db_session.scalar(
            select(QuestionRequest.id).where(
                QuestionRequest.chat_message_id == response_id,
                BROWSER_SWITCH_ACCEPTED,
            )
        )
        is not None
    )


def offer_browser_switch__no_commit(
    db_session: Session,
    *,
    chat_session_id: UUID,
    response_id: int,
    tool_call_id: str,
    browser: BrowserTarget,
    reason: str,
) -> tuple[dict[str, ToolQuestion], list[str]]:
    lock_agent(db_session, str(chat_session_id))
    pending = db_session.scalars(
        select(QuestionRequest.id).where(
            QuestionRequest.chat_session_id == chat_session_id,
            QuestionRequest.outcome.is_(None),
            _BROWSER.is_not(None),
        )
    ).all()
    superseded = resolve_question_requests__no_commit(
        db_session,
        QuestionOutcome.CANCELLED,
        question_request_ids=pending,
    )
    question = ToolQuestion(
        id="browser_switch",
        header="Browser",
        question=reason,
        browser_switch=browser,
        options=[
            ToolQuestionOption(
                label=SWITCH_LABEL, description=f"Use {browser.value} for this chat."
            ),
            ToolQuestionOption(
                label=NOT_CONNECTED_LABEL, description="Keep the current browser."
            ),
        ],
    )
    request_id = uuid4()
    create_question_request__no_commit(
        db_session,
        question_request_id=request_id,
        chat_session_id=chat_session_id,
        chat_message_id=response_id,
        tool_call_id=tool_call_id,
        questions=[question.model_dump(mode="json")],
    )
    return {str(request_id): question}, [str(item) for item in superseded]


def create_question_request__no_commit(
    db_session: Session,
    *,
    question_request_id: UUID,
    chat_session_id: UUID,
    chat_message_id: int,
    tool_call_id: str,
    questions: list[dict[str, JsonValue]],
    elicitation: dict[str, JsonValue] | None = None,
) -> None:
    db_session.execute(
        insert(QuestionRequest).values(
            id=question_request_id,
            chat_session_id=chat_session_id,
            chat_message_id=chat_message_id,
            tool_call_id=tool_call_id,
            questions=sanitize_json_like(questions),
            elicitation=sanitize_json_like(elicitation)
            if elicitation is not None
            else None,
        )
    )


def get_question_request_for_user(
    db_session: Session, question_request_id: UUID, user_id: UUID
) -> QuestionRequest | None:
    return db_session.scalar(
        select(QuestionRequest)
        .join(ChatSession, ChatSession.id == QuestionRequest.chat_session_id)
        .where(
            QuestionRequest.id == question_request_id,
            ChatSession.user_id == user_id,
            ChatSession.deleted.is_(False),
        )
    )


def get_waiting_question_request_id(
    db_session: Session, chat_session_id: UUID, user_id: UUID
) -> UUID | None:
    """A request of the user's chat that holds up its response, if one waits.
    A typed message answers it and the other requests of its turn."""
    return db_session.scalar(
        select(QuestionRequest.id)
        .join(ChatSession, ChatSession.id == QuestionRequest.chat_session_id)
        .where(
            QuestionRequest.chat_session_id == chat_session_id,
            QuestionRequest.outcome.is_(None),
            HOLDS_RESPONSE,
            ChatSession.user_id == user_id,
            ChatSession.deleted.is_(False),
        )
        .order_by(QuestionRequest.created_at.desc())
        .limit(1)
    )


def resolve_question_requests__no_commit(
    db_session: Session,
    outcome: QuestionOutcome,
    *,
    question_request_ids: Collection[UUID] | None = None,
    chat_message_ids: Collection[int] | None = None,
    answered_via: QuestionAnsweredVia | None = None,
    answers: list[dict[str, JsonValue]] | None = None,
    message: str | None = None,
) -> list[UUID]:
    """End the given requests, or the responses' requests, that still wait:
    answered from the card or by a typed message, DECLINED on the card of an
    MCP server's form, or CANCELLED when nothing waits for them anymore. The
    responses' requests leave out app and browser offers, which only their
    own card answers. Returns the IDs that ended here."""
    return list(
        db_session.scalars(
            update(QuestionRequest)
            .where(
                QuestionRequest.outcome.is_(None),
                QuestionRequest.id.in_(question_request_ids)
                if question_request_ids is not None
                else QuestionRequest.chat_message_id.in_(chat_message_ids or [])
                & HOLDS_RESPONSE,
            )
            .values(
                outcome=outcome,
                answered_via=answered_via,
                answers=sanitize_json_like(answers) if answers is not None else None,
                message=sanitize_string(message) if message is not None else None,
                resolved_at=func.now(),
            )
            .returning(QuestionRequest.id)
        ).all()
    )


def get_question_requests(
    db_session: Session, question_request_ids: Collection[UUID]
) -> dict[UUID, QuestionRequest]:
    """The saved requests by ID; deleting their chat or response deletes them."""
    if not question_request_ids:
        return {}
    return {
        row.id: row
        for row in db_session.scalars(
            select(QuestionRequest)
            .where(QuestionRequest.id.in_(question_request_ids))
            .execution_options(populate_existing=True)
        )
    }


def get_response_question_requests(
    db_session: Session, chat_message_ids: Collection[int]
) -> list[QuestionRequest]:
    """The requests of these responses, in the order they were made."""
    return list(
        db_session.scalars(
            select(QuestionRequest)
            .where(QuestionRequest.chat_message_id.in_(chat_message_ids))
            .order_by(QuestionRequest.created_at, QuestionRequest.id)
            .execution_options(populate_existing=True)
        )
    )
