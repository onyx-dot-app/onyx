from collections.abc import Iterator
from concurrent.futures import Future
from functools import partial
from uuid import UUID

from slack_sdk import WebClient

from onyx.auth.users import get_anonymous_user
from onyx.chat.chat_utils import create_chat_session_from_request
from onyx.chat.models import AnswerStreamPart, ChatResponseOutcome
from onyx.configs.constants import DEFAULT_PERSONA_ID, MessageType
from onyx.configs.onyxbot_configs import (
    ONYX_BOT_DISABLE_DOCS_ONLY_ANSWER,
    ONYX_BOT_DISPLAY_ERROR_MSGS,
)
from onyx.context.search.models import BaseFilters
from onyx.db.chat import get_slack_thread_chat_session
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.models import SlackChannelConfig, User
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.onyxbot.slack.delivery import AnswerDelivery
from onyx.onyxbot.slack.files import store_message_files
from onyx.onyxbot.slack.handlers.handle_regular_answer import (
    SLACK_PERSONA_ACCESS_DENIED_MESSAGE,
    load_answer_setup,
    rate_limits,
    resolve_channel_references,
    usable_search_tool_id,
)
from onyx.onyxbot.slack.handlers.handle_tool_cards import answer_with_reply
from onyx.onyxbot.slack.models import (
    SlackMessageInfo,
    ThreadMessage,
    ThreadTurnContext,
    TurnOutcome,
)
from onyx.onyxbot.slack.thread_turn import (
    continue_response,
    failure_text,
    live_answer,
    live_parts,
    one_turn_per_thread,
    remember_bot_thread,
    remember_seen_message,
    run_thread_turn,
    seen_message_ts,
    wait_until_session_idle,
)
from onyx.onyxbot.slack.utils import (
    get_channel_name_from_id,
    respond_in_thread_or_channel,
)
from onyx.prompts.slack_bot import FILES_WITHOUT_TEXT, UNTAGGED_MESSAGE_INSTRUCTION
from onyx.server.query_and_chat.models import (
    ChatSessionCreationRequest,
    MessageOrigin,
    MessageResponseIDInfo,
    SendMessageRequest,
)
from onyx.server.query_and_chat.token_limit import check_token_rate_limits
from onyx.tools.models import CapabilityEntry, ToolOptions
from onyx.utils.logger import OnyxLoggingAdapter


def _thread_line(message: ThreadMessage) -> str:
    if message.role == MessageType.ASSISTANT:
        return f"AI: {message.message}"
    return f"{message.sender or 'Unknown User'}: {message.message}"


def build_turn_message(
    message: ThreadMessage,
    earlier_messages: list[ThreadMessage],
    channel_name: str | None,
    name_sender: bool,
) -> str:
    """The saved user message of one Slack thread message. Each thread message
    is its own turn, so the session history holds the whole thread. The first
    turn of a session also carries the thread messages from before it."""
    text = _thread_line(message) if name_sender else message.message
    if not earlier_messages:
        return text
    where = f" in #{channel_name}" if channel_name else ""
    earlier = "\n".join(_thread_line(m) for m in earlier_messages)
    return f"Earlier messages in this Slack thread{where}:\n{earlier}\n\n{text}"


def _earlier_messages(
    history: list[ThreadMessage], is_new_session: bool, seen_ts: str | None
) -> list[ThreadMessage]:
    """The thread messages that the session does not hold yet: all of them for
    a new session, else the people's messages after the last message it took
    in. Replies that the channel did not answer (a tag-only or private-answer
    channel) reach the session this way; the bot's answers are already in it.
    With no seen mark (a first turn that failed, or a mark that expired), the
    whole thread goes again: a repeat costs less than a lost message."""
    if is_new_session or seen_ts is None:
        return history
    return [
        m
        for m in history
        if m.role != MessageType.ASSISTANT
        and m.ts is not None
        and float(m.ts) > float(seen_ts)
    ]


def _remember_once_saved(
    parts: Iterator[AnswerStreamPart], chat_session_id: UUID, message_ts: str
) -> Iterator[AnswerStreamPart]:
    """Record the message as seen once the chat saved it. A refused request
    (an answer still waits for approval) saves nothing, so the next turn
    carries this message as an earlier one."""
    for part in parts:
        if isinstance(part, MessageResponseIDInfo) and part.user_message_id:
            remember_seen_message(chat_session_id, message_ts)
        yield part


def _resolve_chat_session(
    message_info: SlackMessageInfo,
    persona_id: int,
    search_user: User,
) -> tuple[UUID, bool]:
    slack_thread_id = (
        None if message_info.is_slash_command else message_info.thread_to_respond
    )
    with get_session_with_current_tenant() as db_session:
        if slack_thread_id is not None:
            existing = get_slack_thread_chat_session(
                slack_thread_id=slack_thread_id,
                user_id=search_user.id,
                persona_id=persona_id,
                db_session=db_session,
            )
            if existing is not None:
                return existing.id, False
        created = create_chat_session_from_request(
            ChatSessionCreationRequest(persona_id=persona_id),
            search_user,
            db_session,
            onyxbot_flow=True,
            slack_thread_id=slack_thread_id,
        )
        return created.id, True


def handle_agent_answer(
    message_info: SlackMessageInfo,
    slack_channel_config: SlackChannelConfig,
    receiver_ids: list[str] | None,
    client: WebClient,
    channel: str,
    logger: OnyxLoggingAdapter,
    should_respond_with_error_msgs: bool = ONYX_BOT_DISPLAY_ERROR_MSGS,
    disable_docs_only_answer: bool = ONYX_BOT_DISABLE_DOCS_ONLY_ANSWER,
) -> bool:
    channel_conf = slack_channel_config.channel_config
    messages = message_info.thread_messages
    message_ts_to_respond_to = message_info.msg_to_respond
    is_slash_command = message_info.is_slash_command

    send_as_ephemeral = (
        channel_conf.get("is_ephemeral", False) or is_slash_command
    ) and not message_info.is_bot_dm

    target_thread_ts = (
        None if send_as_ephemeral and len(messages) < 2 else message_ts_to_respond_to
    )
    target_receiver_ids = (
        [message_info.sender_id]
        if message_info.sender_id and send_as_ephemeral
        else receiver_ids
    )

    persona_id = slack_channel_config.persona_id
    if persona_id is None:
        logger.warning("No persona found for channel config, using default persona")
        persona_id = DEFAULT_PERSONA_ID

    setup = load_answer_setup(message_info.email, persona_id)
    if setup is None:
        logger.info("Skipping Slack answer: user cannot access persona %s", persona_id)
        private = bool(message_info.sender_id) and not message_info.is_bot_dm
        respond_in_thread_or_channel(
            client=client,
            channel=channel,
            receiver_ids=[message_info.sender_id] if private else None,
            text=SLACK_PERSONA_ACCESS_DENIED_MESSAGE,
            thread_ts=target_thread_ts,
            send_as_ephemeral=private,
        )
        return False

    logger.info(
        "Using persona %s for channel config. Restricting bot to use document sets: %s",
        setup.persona.name,
        setup.document_set_names,
    )

    *history_messages, user_message = messages
    # The seen mark is the message the turn takes in. "Generate Full Answer"
    # takes the newest question of the thread, which is not the message it
    # answers.
    seen_ts = user_message.ts or message_ts_to_respond_to

    resolved_message, channel_tags = resolve_channel_references(
        message=user_message.message,
        client=client,
        logger=logger,
    )

    user_message = ThreadMessage(
        message=resolved_message or (FILES_WITHOUT_TEXT if message_info.files else ""),
        sender=user_message.sender,
        role=user_message.role,
    )

    channel_name = message_info.channel_name
    if channel_name is None:
        channel_name, _ = get_channel_name_from_id(client=client, channel_id=channel)

    # A public answer runs as the anonymous user, so it reads only public documents.
    search_user = (
        setup.user
        if message_info.is_bot_dm or send_as_ephemeral
        else get_anonymous_user()
    )

    if not message_ts_to_respond_to and not is_slash_command:
        raise RuntimeError(
            "No message timestamp to respond to in `handle_message`. This should never happen."
        )

    # Same budgets as the chat route, charged to the principal that records
    # this answer's usage.
    try:
        check_token_rate_limits(setup.usage_user)
    except OnyxError as e:
        if e.error_code != OnyxErrorCode.RATE_LIMITED:
            raise
        logger.info("Skipping Slack answer: usage budget reached")
        respond_in_thread_or_channel(
            client=client,
            channel=channel,
            receiver_ids=target_receiver_ids,
            text=e.detail,
            thread_ts=target_thread_ts,
            send_as_ephemeral=send_as_ephemeral,
        )
        return False

    context = ThreadTurnContext(
        message_info=message_info,
        channel_conf=channel_conf,
        offer_ephemeral_publication=send_as_ephemeral
        and target_receiver_ids is not None
        and len(target_receiver_ids) == 1,
        channel_tags=channel_tags,
        drop_uncited_answer="well_answered_postfilter"
        in channel_conf.get("answer_filters", [])
        and not message_info.bypass_filters
        and not message_info.is_thread_follow_up
        and not channel_tags,
        drop_docs_only_answer=disable_docs_only_answer,
        show_errors=should_respond_with_error_msgs,
    )
    delivery = AnswerDelivery(
        client,
        message_info,
        thread_ts=target_thread_ts,
        receiver_ids=target_receiver_ids,
    )

    slack_thread_id = None if is_slash_command else message_info.thread_to_respond
    with one_turn_per_thread(channel, slack_thread_id):
        try:
            rate_limits(client, channel, message_ts_to_respond_to)(lambda: None)()

            # Prefer retrieval when this persona has usable search. Evidence and
            # citation safeguards still apply when the model chooses to search.
            preferred_search_tool_id = usable_search_tool_id(setup)

            chat_session_id, is_new_session = _resolve_chat_session(
                message_info=message_info,
                persona_id=setup.persona.id,
                search_user=search_user,
            )
            if slack_thread_id is not None:
                remember_bot_thread(
                    slack_channel_config.slack_bot_id,
                    channel,
                    slack_thread_id,
                    chat_session_id,
                )
            last_seen_ts = None if is_new_session else seen_message_ts(chat_session_id)
            wait_until_session_idle(chat_session_id)
            # A reply to the bot's question answers it and continues the
            # response, as a typed message does in the web chat. Files alone
            # answer nothing: the turn then says that a question waits.
            answered = (
                answer_with_reply(chat_session_id, search_user.id, resolved_message)
                if not is_new_session
                and not search_user.is_anonymous
                and resolved_message.strip()
                else None
            )
            if answered is not None:
                if slack_thread_id is not None and seen_ts:
                    remember_seen_message(chat_session_id, seen_ts)
                # A question takes only text: the files of the reply are not read.
                context.rejected_files = [
                    file.name or file.id for file in message_info.files
                ]
                outcome = continue_response(
                    chat_session_id,
                    search_user.id,
                    answered,
                    lambda: (delivery, context),
                )
                return outcome is TurnOutcome.FAILED
            file_descriptors, context.rejected_files = store_message_files(
                message_info.files, client, search_user
            )
        except Exception as e:
            logger.exception("Unable to prepare the Slack answer")
            delivery.fail(failure_text(context, str(e)))
            return True

        new_message_request = SendMessageRequest(
            message=build_turn_message(
                user_message,
                _earlier_messages(history_messages, is_new_session, last_seen_ts),
                channel_name,
                name_sender=not message_info.is_bot_dm,
            ),
            tool_options=ToolOptions(
                preferred=CapabilityEntry(tool_id=preferred_search_tool_id)
                if preferred_search_tool_id is not None
                else None,
                internal_search_filters=BaseFilters(
                    source_type=None,
                    document_set=setup.document_set_names,
                    tags=channel_tags or None,
                ),
            ),
            file_descriptors=file_descriptors,
            deep_research=False,
            origin=MessageOrigin.SLACKBOT,
            chat_session_id=chat_session_id,
            stream=False,
        )
        response_future = Future[ChatResponseOutcome]()
        parts = live_parts(
            new_message_request,
            user=search_user,
            usage_user_id=setup.usage_user.id,
            additional_context=UNTAGGED_MESSAGE_INSTRUCTION
            if message_info.is_thread_follow_up
            else None,
            slack_context=message_info.slack_context,
            response_future=response_future,
        )
        if slack_thread_id is not None and seen_ts:
            parts = _remember_once_saved(parts, chat_session_id, seen_ts)
        outcome = run_thread_turn(
            parts,
            partial(live_answer, response_future),
            delivery,
            context,
        )
    return outcome is TurnOutcome.FAILED
