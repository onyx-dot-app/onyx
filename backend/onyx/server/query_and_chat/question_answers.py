"""Saving a user's answers to the questions that a chat agent asked."""

from uuid import UUID

from pydantic import BaseModel, JsonValue
from sqlalchemy.orm import Session

from onyx.browser_extension.relay import connected_installations, end_grant
from onyx.chat.connections import answer_connect_card__no_commit
from onyx.chat.models import SavedToolQuestion
from onyx.chat.process_message import process_chat_query
from onyx.chat.tool_questions import card_answers, connect_target, connected
from onyx.db.approval_request import has_pending_approval_requests
from onyx.db.chat import (
    foreground_tree_response_ids,
    get_chat_session_by_id,
    get_selected_branch,
    lock_agent,
    response_invocation_chain,
)
from onyx.db.chat_inputs import chat_message_content
from onyx.db.enums import QuestionAnsweredVia, QuestionOutcome
from onyx.db.models import User
from onyx.db.question_request import (
    get_question_request_for_user,
    get_response_question_requests,
    resolve_question_requests__no_commit,
)
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.microvm.availability import browser_tools_available, sandbox_tools_available
from onyx.server.query_and_chat.models import ChatQuestionAnswersRequest
from onyx.server.settings.store import load_browser_enabled
from onyx.tools.tool_implementations.mcp.elicitation import elicitation_content
from onyx.tools.tool_implementations.question.models import SWITCH_LABEL
from onyx.tools.tool_implementations.sandbox.models import BrowserTarget
from onyx.utils.postgres_sanitization import sanitize_string
from shared_configs.contextvars import get_current_tenant_id


class AnsweredQuestions(BaseModel):
    chat_session_id: UUID
    response_id: int
    answered_question_request_ids: list[UUID]


def answer_questions__no_commit(
    db_session: Session,
    user: User,
    question_request_id: UUID,
    body: ChatQuestionAnswersRequest,
) -> AnsweredQuestions:
    """Save `body` as the user's answer to a question request of theirs, as
    `answer_questions` in `chat_backend.py` describes. The caller commits,
    then continues the response with `dispatch_pending_chat_messages`."""
    question = get_question_request_for_user(db_session, question_request_id, user.id)
    if question is None:
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "Question request not found")
    chat_session = get_chat_session_by_id(
        chat_session_id=question.chat_session_id,
        user_id=user.id,
        db_session=db_session,
    )
    saved = SavedToolQuestion.model_validate(question)
    response_id = question.chat_message_id
    if body.message is not None:
        # The admin's query hook sees typed text, as it sees a chat message.
        message = chat_message_content(
            process_chat_query(
                sanitize_string(body.message), chat_session, user, db_session
            )
        )

        asked_at = question.created_at
        # A background agent and its invoker do not wait for each other, so
        # the message answers the questions of the nearest run that is a
        # turn's root or a background agent, and of its foreground agents.
        turn_response_ids = foreground_tree_response_ids(
            db_session,
            [
                next(
                    row.message_id
                    for row in response_invocation_chain(db_session, response_id)
                    if row.delivers_result or row.spawned_by_message_id is None
                )
            ],
        )

        def answered_by_message() -> list[UUID]:
            # Only a message saved after this question was asked can be a
            # repeat; the same text for a later question answers it.
            return [
                row.id
                for row in get_response_question_requests(db_session, turn_response_ids)
                if row.answered_via == QuestionAnsweredVia.MESSAGE
                and row.message == message
                and row.resolved_at is not None
                and row.resolved_at >= asked_at
            ]

        # A message answers every question of those responses that waits; a
        # retry of it answers none asked since, and returns the questions
        # that it answered. Either includes the question that it was posted
        # to, so a message to a question that ended answers nothing: the
        # request's session rolls back the answers.
        answered = answered_by_message()
        if not answered:
            answered = resolve_question_requests__no_commit(
                db_session,
                QuestionOutcome.ANSWERED,
                chat_message_ids=turn_response_ids,
                answered_via=QuestionAnsweredVia.MESSAGE,
                message=message,
            )
            if question_request_id in answered and has_pending_approval_requests(
                db_session, turn_response_ids
            ):
                raise OnyxError(
                    OnyxErrorCode.APPROVAL_PENDING,
                    "Approve or reject the pending requests before you answer "
                    "with a message",
                )
            # A message that a concurrent request saved is a repeat.
            answered = answered or answered_by_message()
        conflict = question_request_id not in answered
    elif body.decline:
        if saved.elicitation is None:
            raise OnyxError(
                OnyxErrorCode.INVALID_INPUT, "Only an MCP server's form can be declined"
            )
        answered = resolve_question_requests__no_commit(
            db_session,
            QuestionOutcome.DECLINED,
            question_request_ids=[question_request_id],
            answered_via=QuestionAnsweredVia.CARD,
        )
        if not answered:
            db_session.refresh(question)
            saved = SavedToolQuestion.model_validate(question)
        conflict = not answered and saved.outcome != QuestionOutcome.DECLINED
    else:
        answers = [
            answer.model_copy(
                update={
                    "user_note": chat_message_content(
                        process_chat_query(
                            sanitize_string(answer.user_note),
                            chat_session,
                            user,
                            db_session,
                        )
                    )
                    if answer.user_note
                    else answer.user_note
                }
            )
            for answer in card_answers(saved.questions, body.answers or [])
        ]
        if saved.elicitation is not None:
            try:
                elicitation_content(saved.elicitation, answers)
            except ValueError as error:
                raise OnyxError(OnyxErrorCode.INVALID_INPUT, str(error)) from error
        saved_answers: list[dict[str, JsonValue]] = [
            # A field's value is saved only for an MCP server's form.
            answer.model_dump(
                mode="json", exclude={"value"} if answer.value is None else None
            )
            for answer in answers
        ]
        browser = saved.questions[0].browser_switch
        switch = browser is not None and answers[0].option_labels == [SWITCH_LABEL]
        if switch:
            lock_agent(db_session, str(chat_session.id))
        target = connect_target(saved.questions)
        if target is not None:
            answered = (
                [question_request_id]
                if saved.outcome is None
                and answer_connect_card__no_commit(
                    db_session,
                    user,
                    chat_session,
                    question_request_id,
                    target,
                    connected=connected(answers),
                    answers=saved_answers,
                )
                else []
            )
        else:
            answered = resolve_question_requests__no_commit(
                db_session,
                QuestionOutcome.ANSWERED,
                question_request_ids=[question_request_id],
                answered_via=QuestionAnsweredVia.CARD,
                answers=saved_answers,
            )
        if switch and answered:
            selected, _ = get_selected_branch(db_session, chat_session.id)
            if selected is None or selected.id != response_id:
                raise OnyxError(
                    OnyxErrorCode.CONFLICT, "This browser offer has expired."
                )
            use_chrome = browser is BrowserTarget.CHROME
            tenant_id = get_current_tenant_id()
            if use_chrome:
                available = load_browser_enabled(chrome=True) and bool(
                    connected_installations(tenant_id, user.id)
                )
            else:
                available = (
                    load_browser_enabled()
                    and sandbox_tools_available()
                    and browser_tools_available(resumed=False)
                )
            if (
                not available
                or chat_session.incognito_record_mode is not None
                or chat_session.spawned_by_message_id is not None
            ):
                raise OnyxError(
                    OnyxErrorCode.INVALID_INPUT, "This browser is no longer available."
                )
            chat_session.use_chrome = use_chrome
            if not use_chrome:
                end_grant(tenant_id, user.id, chat_session.id, notify=True)
        if not answered:
            # A repeat, also of answers that a concurrent request saved,
            # returns them.
            db_session.refresh(question)
            saved = SavedToolQuestion.model_validate(question)
        conflict = not answered and (saved.answered_via, saved.answers) != (
            QuestionAnsweredVia.CARD,
            answers,
        )
    if conflict:
        raise OnyxError(
            OnyxErrorCode.CONFLICT,
            "This question was already answered or is no longer waiting",
        )
    return AnsweredQuestions(
        chat_session_id=question.chat_session_id,
        response_id=response_id,
        answered_question_request_ids=(
            answered if body.message is not None else [question_request_id]
        ),
    )
