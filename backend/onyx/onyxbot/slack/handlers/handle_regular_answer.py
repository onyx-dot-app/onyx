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
from onyx.context.search.models import BaseFilters, Tag
from onyx.db.chat import get_slack_thread_chat_session
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.models import Persona, SlackChannelConfig, User
from onyx.db.persona import get_persona_by_id
from onyx.db.users import get_or_create_slack_service_account, get_user_by_email
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.onyxbot.slack.constants import SLACK_CHANNEL_REF_PATTERN
from onyx.onyxbot.slack.delivery import AnswerDelivery
from onyx.onyxbot.slack.files import store_message_files
from onyx.onyxbot.slack.handlers.handle_tool_question import answer_with_reply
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
    SlackRateLimiter,
    get_channel_from_id,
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
from onyx.tools.constants import SEARCH_TOOL_ID
from onyx.tools.models import CapabilityEntry, ToolOptions
from onyx.tools.tool_implementations.search.search_tool import SearchTool
from onyx.utils.logger import OnyxLoggingAdapter

srl = SlackRateLimiter()

SLACK_PERSONA_ACCESS_DENIED_MESSAGE = "You don't have access to the Agent that the bot is configured with in this channel."


def resolve_channel_references(
    message: str,
    client: WebClient,
    logger: OnyxLoggingAdapter,
) -> tuple[str, list[Tag]]:
    """Parse Slack channel references from a message, resolve IDs to names,
    replace the raw markup with readable #channel-name, and return channel tags
    for search filtering."""
    tags: list[Tag] = []
    channel_matches = SLACK_CHANNEL_REF_PATTERN.findall(message)
    seen_channel_ids: set[str] = set()

    for channel_id, channel_name_from_markup in channel_matches:
        if channel_id in seen_channel_ids:
            continue
        seen_channel_ids.add(channel_id)

        channel_name = channel_name_from_markup or None

        if not channel_name:
            try:
                channel_info = get_channel_from_id(client=client, channel_id=channel_id)
                channel_name = channel_info.get("name") or None
            except Exception:
                logger.warning("Failed to resolve channel name for ID: %s", channel_id)

            if not channel_name:
                continue

        if channel_name_from_markup:
            message = message.replace(
                f"<#{channel_id}|{channel_name_from_markup}>",
                f"#{channel_name}",
            )
        else:
            message = message.replace(
                f"<#{channel_id}>",
                f"#{channel_name}",
            )
        tags.append(Tag(tag_key="Channel", tag_value=channel_name))

    return message, tags


def _wait_for_answer_slot(
    client: WebClient, channel: str, thread_ts: str | None
) -> None:
    if not srl.is_available():
        func_randid, position = srl.init_waiter()
        srl.notify(client, channel, position, thread_ts)
        while not srl.is_available():
            srl.waiter(func_randid)
    srl.acquire_slot()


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


def handle_regular_answer(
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
        slack_channel_config.channel_config.get("is_ephemeral", False)
        or message_info.is_slash_command
    ) and not message_info.is_bot_dm

    # If the channel is configured to respond with an ephemeral message,
    # or the message is a dm to the Onyx bot, we should use the proper onyx user from the email.
    # This will make documents privately accessible to the user available to Onyx Bot answers.
    # Otherwise - if not ephemeral or DM to Onyx Bot - we use anonymous user to restrict
    # to public docs.

    target_thread_ts = (
        None
        if send_as_ephemeral and len(message_info.thread_messages) < 2
        else message_ts_to_respond_to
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

    # Read everything the answer needs in one short session. The answer opens
    # its own sessions, so no connection stays checked out across the LLM,
    # search, rate-limit waits and Slack calls.
    persona: Persona | None = None
    usage_user: User | None = None
    document_set_names: list[str] = []
    preferred_search_tool_id: int | None = None
    with get_session_with_current_tenant() as db_session:
        resolved_user = (
            get_user_by_email(message_info.email, db_session)
            if message_info.email
            else None
        )
        user = resolved_user or get_anonymous_user()

        try:
            persona = get_persona_by_id(
                persona_id=persona_id,
                user=user,
                db_session=db_session,
                is_for_edit=False,
            )
        except ValueError:
            pass

        if persona is not None:
            usage_user = resolved_user or get_or_create_slack_service_account(
                db_session
            )
            document_set_names = [
                document_set.name for document_set in persona.document_sets
            ]
            preferred_search_tool_id = next(
                (
                    tool.id
                    for tool in persona.tools
                    if tool.in_code_tool_id == SEARCH_TOOL_ID and tool.enabled
                ),
                None,
            )

    # usage_user is set whenever persona is; the check narrows its type.
    if persona is None or usage_user is None:
        logger.info(
            "Skipping Slack answer: user cannot access persona %s",
            persona_id,
        )

        if not message_info.is_bot_dm and message_info.sender_id:
            access_denied_receiver_ids = [message_info.sender_id]
        else:
            access_denied_receiver_ids = None
            if not message_info.is_bot_dm:
                logger.warning(
                    "Unable to send ephemeral Slack persona access denial: missing Slack sender ID"
                )

        try:
            respond_in_thread_or_channel(
                client=client,
                channel=channel,
                receiver_ids=access_denied_receiver_ids,
                text=SLACK_PERSONA_ACCESS_DENIED_MESSAGE,
                thread_ts=target_thread_ts,
                send_as_ephemeral=access_denied_receiver_ids is not None,
            )
        except Exception:
            logger.exception("Unable to send Slack persona access denial")
        return False

    logger.info(
        "Using persona %s for channel config. Restricting bot to use document sets: %s",
        persona.name,
        document_set_names,
    )

    user_message = messages[-1]
    history_messages = messages[:-1]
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
        message=resolved_message
        or (FILES_WITHOUT_TEXT if message_info.files else resolved_message),
        sender=user_message.sender,
        role=user_message.role,
    )

    channel_name, _ = get_channel_name_from_id(
        client=client,
        channel_id=channel,
    )

    can_search_over_private_docs = message_info.is_bot_dm or send_as_ephemeral
    search_user = user if can_search_over_private_docs else get_anonymous_user()

    if not message_ts_to_respond_to and not is_slash_command:
        raise RuntimeError(
            "No message timestamp to respond to in `handle_message`. This should never happen."
        )

    # Same budgets as the chat route, charged to the principal that records
    # this answer's usage.
    try:
        check_token_rate_limits(usage_user)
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

    only_respond_if_citations = bool(
        channel_conf
        and "well_answered_postfilter" in channel_conf.get("answer_filters", [])
    )
    context = ThreadTurnContext(
        message_info=message_info,
        channel_conf=channel_conf,
        offer_ephemeral_publication=send_as_ephemeral
        and target_receiver_ids is not None
        and len(target_receiver_ids) == 1,
        channel_tags=channel_tags,
        drop_uncited_answer=only_respond_if_citations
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
            _wait_for_answer_slot(client, channel, message_ts_to_respond_to)

            # Prefer retrieval when this persona has usable search. Evidence and
            # citation safeguards still apply when the model chooses to search.
            if preferred_search_tool_id is not None:
                with get_session_with_current_tenant() as db_session:
                    search_available = SearchTool.is_available(db_session)
                if not search_available:
                    preferred_search_tool_id = None

            chat_session_id, is_new_session = _resolve_chat_session(
                message_info=message_info,
                persona_id=persona.id,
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
            # response, as a typed message does in the web chat.
            answered = (
                answer_with_reply(chat_session_id, search_user.id, user_message.message)
                if not is_new_session
                and not search_user.is_anonymous
                and user_message.message.strip()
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
                    answered.chat_session_id,
                    search_user.id,
                    answered.response_id,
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
                    document_set=document_set_names,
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
            usage_user_id=usage_user.id,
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
