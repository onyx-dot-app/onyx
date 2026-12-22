from functools import partial
from uuid import UUID

from slack_sdk.socket_mode.request import SocketModeRequest
from slack_sdk.webhook import WebhookClient

from onyx.chat.models import SavedToolQuestion
from onyx.connectors.slack.utils import expert_info_from_slack_id
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.question_request import (
    get_question_request_for_user,
    get_waiting_question_request_id,
)
from onyx.db.users import fetch_user_by_id
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.onyxbot.slack.blocks import build_tool_question_blocks
from onyx.onyxbot.slack.formatting import escape_slack_specials
from onyx.onyxbot.slack.handlers.handle_tool_approval import (
    card_thread,
    may_answer,
    slack_chat_user,
    start_card_delivery,
)
from onyx.onyxbot.slack.thread_turn import continue_response
from onyx.onyxbot.slack.utils import (
    TenantSocketModeClient,
    bot_user_info_fetcher,
    respond_in_thread_or_channel,
)
from onyx.server.query_and_chat.models import (
    AnsweredQuestions,
    ChatQuestionAnswersRequest,
)
from onyx.server.query_and_chat.question_answers import answer_questions__no_commit
from onyx.server.query_and_chat.streaming_models import ToolQuestionRequest
from onyx.tools.tool_implementations.question.models import ToolQuestionAnswer
from onyx.utils.logger import setup_logger

logger = setup_logger()

ONLY_ASKER_CAN_ANSWER = "Only the person who asked can answer this."
ALREADY_ANSWERED = "This question was already answered or no longer waits."


def answer_slack_question(
    question_request_id: UUID, option_index: int, email: str | None
) -> tuple[UUID, AnsweredQuestions, ToolQuestionRequest, str] | None:
    """Answer a single-choice question with the option the user clicked:
    the user's ID, what was answered, the card and the chosen label."""
    with get_session_with_current_tenant() as db_session:
        user = slack_chat_user(db_session, email)
        row = (
            get_question_request_for_user(db_session, question_request_id, user.id)
            if user is not None
            else None
        )
        if user is None or row is None:
            return None
        saved = SavedToolQuestion.model_validate(row)
        question = saved.questions[0]
        if not 0 <= option_index < len(question.options):
            raise OnyxError(OnyxErrorCode.INVALID_INPUT, "Unknown option")
        label = question.options[option_index].label
        answered = answer_questions__no_commit(
            db_session,
            user,
            question_request_id,
            ChatQuestionAnswersRequest(
                answers=[
                    ToolQuestionAnswer(question_id=question.id, option_labels=[label])
                ]
            ),
        )
        db_session.commit()
        card = ToolQuestionRequest(
            question_request_id=str(saved.id),
            tool_call_id=saved.tool_call_id,
            questions=saved.questions,
            elicitation=saved.elicitation,
        )
        return user.id, answered, card, label


def answer_with_reply(
    chat_session_id: UUID, user_id: UUID, message: str
) -> AnsweredQuestions | None:
    """Answer the questions that wait in the user's chat with their thread
    reply, as a typed message answers them in the web chat. None when no
    question waits, or an approval waits first: the reply then starts a turn,
    which says what waits."""
    with get_session_with_current_tenant() as db_session:
        question_request_id = get_waiting_question_request_id(
            db_session, chat_session_id, user_id
        )
        user = fetch_user_by_id(db_session, user_id)
        if question_request_id is None or user is None or not may_answer(user):
            return None
        try:
            answered = answer_questions__no_commit(
                db_session,
                user,
                question_request_id,
                ChatQuestionAnswersRequest(message=message),
            )
        except OnyxError as e:
            if e.error_code in (
                OnyxErrorCode.APPROVAL_PENDING,
                OnyxErrorCode.CONFLICT,
            ):
                return None
            raise
        db_session.commit()
    return answered


def handle_tool_question_button(
    req: SocketModeRequest, client: TenantSocketModeClient
) -> None:
    payload = req.payload
    channel_id: str = payload["container"]["channel_id"]
    thread_ts, _ = card_thread(payload)
    slack_user_id: str = payload["user"]["id"]
    web_client = client.web_client
    request_id, option_index = payload["actions"][0]["value"].rsplit(":", 1)

    expert_info = expert_info_from_slack_id(
        slack_user_id, bot_user_info_fetcher(web_client), user_cache={}
    )
    email = expert_info.email if expert_info else None
    try:
        result = answer_slack_question(UUID(request_id), int(option_index), email)
    except OnyxError as e:
        if e.error_code != OnyxErrorCode.CONFLICT:
            raise
        result = None
        refusal = ALREADY_ANSWERED
    else:
        refusal = ONLY_ASKER_CAN_ANSWER
    if result is None:
        respond_in_thread_or_channel(
            client=web_client,
            channel=channel_id,
            receiver_ids=[slack_user_id],
            text=refusal,
            thread_ts=thread_ts,
        )
        return

    user_id, answered, card, label = result
    answered_line = f"<@{slack_user_id}> answered: {escape_slack_specials(label)}"
    # The input is saved: a card that cannot be updated must not leave the
    # response parked.
    try:
        WebhookClient(url=payload["response_url"]).send(
            replace_original=True,
            text=answered_line,
            blocks=build_tool_question_blocks(card, answered=answered_line),
        )
    except Exception:
        logger.exception("Could not update the Slack card")
    continue_response(
        answered.chat_session_id,
        user_id,
        answered.response_id,
        partial(start_card_delivery, req, client, email),
    )
