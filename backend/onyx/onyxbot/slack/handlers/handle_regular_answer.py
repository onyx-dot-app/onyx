import functools
from collections.abc import Callable
from typing import Any, Optional, TypeVar
from uuid import UUID

from slack_sdk import WebClient

from onyx.auth.users import get_anonymous_user
from onyx.chat.chat_utils import create_chat_session_from_request
from onyx.chat.models import ChatFullResponse
from onyx.chat.process_message import run_chat_turn
from onyx.configs.constants import DEFAULT_PERSONA_ID, MessageType
from onyx.configs.onyxbot_configs import (
    ONYX_BOT_DISABLE_DOCS_ONLY_ANSWER,
    ONYX_BOT_DISPLAY_ERROR_MSGS,
    ONYX_BOT_NUM_RETRIES,
    ONYX_BOT_REACT_EMOJI,
)
from onyx.context.search.models import BaseFilters, Tag
from onyx.db.chat import get_slack_thread_chat_session
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.models import Persona, SlackChannelConfig, User
from onyx.db.persona import get_persona_by_id
from onyx.db.users import get_or_create_slack_service_account, get_user_by_email
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.integrations.models import ApprovalMode
from onyx.onyxbot.slack.blocks import build_slack_response_blocks
from onyx.onyxbot.slack.constants import SLACK_CHANNEL_REF_PATTERN
from onyx.onyxbot.slack.models import SlackMessageInfo, ThreadMessage
from onyx.onyxbot.slack.utils import (
    SlackRateLimiter,
    get_channel_from_id,
    get_channel_name_from_id,
    respond_in_thread_or_channel,
    update_emote_react,
)
from onyx.server.query_and_chat.models import (
    ChatSessionCreationRequest,
    MessageOrigin,
    SendMessageRequest,
)
from onyx.server.query_and_chat.token_limit import check_token_rate_limits
from onyx.tools.constants import SEARCH_TOOL_ID
from onyx.tools.models import CapabilityEntry, ToolOptions
from onyx.tools.tool_implementations.search.search_tool import SearchTool
from onyx.utils.logger import OnyxLoggingAdapter
from onyx.utils.retry_wrapper import retry_builder
from shared_configs.contextvars import CURRENT_USER_ID_CONTEXTVAR

srl = SlackRateLimiter()

RT = TypeVar("RT")  # return type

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


def rate_limits(
    client: WebClient, channel: str, thread_ts: Optional[str]
) -> Callable[[Callable[..., RT]], Callable[..., RT]]:
    def decorator(func: Callable[..., RT]) -> Callable[..., RT]:
        @functools.wraps(func)
        def wrapper(*args: Any, **kwargs: Any) -> RT:
            if not srl.is_available():
                func_randid, position = srl.init_waiter()
                srl.notify(client, channel, position, thread_ts)
                while not srl.is_available():
                    srl.waiter(func_randid)
            srl.acquire_slot()
            return func(*args, **kwargs)

        return wrapper

    return decorator


def build_slack_context_str(
    messages: list[ThreadMessage], channel_name: str | None
) -> str | None:
    if not messages:
        return None

    if channel_name:
        slack_context_str = f"The following is a thread in Slack in channel {channel_name}:\n====================\n"
    else:
        slack_context_str = (
            "The following is a thread from Slack:\n====================\n"
        )

    message_strs: list[str] = []
    for message in messages:
        if message.role == MessageType.USER:
            message_text = f"{message.sender or 'Unknown User'}:\n{message.message}"
        elif message.role == MessageType.ASSISTANT:
            message_text = f"AI:\n{message.message}"
        else:
            message_text = f"{message.role.value.upper()}:\n{message.message}"
        message_strs.append(message_text)

    return slack_context_str + "\n\n".join(message_strs)


def thread_messages_since_last_answer(
    history_messages: list[ThreadMessage],
) -> list[ThreadMessage]:
    """The thread messages after the bot's last answer. The session already
    holds the earlier turns."""
    for index in range(len(history_messages) - 1, -1, -1):
        if history_messages[index].role == MessageType.ASSISTANT:
            return history_messages[index + 1 :]
    return history_messages


def _resolve_chat_session(
    message_info: SlackMessageInfo,
    persona_id: int,
    search_user: User,
) -> tuple[UUID, bool]:
    """The session for this answer and whether it is new. A Slack thread keeps
    one session for each search identity, so follow-ups continue it."""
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
    feedback_reminder_id: str | None,
    num_retries: int = ONYX_BOT_NUM_RETRIES,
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

        if feedback_reminder_id and message_info.sender_id:
            try:
                client.chat_deleteScheduledMessage(
                    channel=message_info.sender_id,
                    scheduled_message_id=feedback_reminder_id,
                )
            except Exception:
                logger.exception(
                    "Unable to delete scheduled feedback reminder after Slack persona access denial"
                )

        if not is_slash_command:
            update_emote_react(
                emoji=ONYX_BOT_REACT_EMOJI,
                channel=message_info.channel_to_respond,
                message_ts=message_info.msg_to_respond,
                remove=True,
                client=client,
            )
        return False

    logger.info(
        "Using persona %s for channel config. Restricting bot to use document sets: %s",
        persona.name,
        document_set_names,
    )

    user_message = messages[-1]
    history_messages = messages[:-1]

    resolved_message, channel_tags = resolve_channel_references(
        message=user_message.message,
        client=client,
        logger=logger,
    )

    user_message = ThreadMessage(
        message=resolved_message,
        sender=user_message.sender,
        role=user_message.role,
    )

    channel_name, _ = get_channel_name_from_id(
        client=client,
        channel_id=channel,
    )

    # In a DM or an ephemeral answer, search with the asker's access. Anywhere
    # else, search public documents ONLY, so nothing private reaches the channel.
    can_search_over_private_docs = message_info.is_bot_dm or send_as_ephemeral
    search_user = user if can_search_over_private_docs else get_anonymous_user()

    if not message_ts_to_respond_to and not is_slash_command:
        raise RuntimeError(
            "No message timestamp to respond to in `handle_message`. This should never happen."
        )

    @retry_builder(
        tries=num_retries,
        delay=0.25,
        backoff=2,
    )
    @rate_limits(client=client, channel=channel, thread_ts=message_ts_to_respond_to)
    def _get_slack_answer(
        new_message_request: SendMessageRequest,
        slack_context_str: str | None,
        onyx_user: User,
    ) -> ChatFullResponse:
        token = CURRENT_USER_ID_CONTEXTVAR.set(str(usage_user.id))
        try:
            answer = run_chat_turn(
                new_msg_req=new_message_request,
                user=onyx_user,
                additional_context=slack_context_str,
                slack_context=message_info.slack_context,
                # Slack cannot show approval requests, so an action that
                # would ask is not offered.
                approval_mode=ApprovalMode.NO_APPROVER,
            )
        finally:
            CURRENT_USER_ID_CONTEXTVAR.reset(token)

        if answer.error_msg:
            raise RuntimeError(answer.error_msg)

        return answer

    try:
        check_token_rate_limits(usage_user)
    except OnyxError as e:
        if e.error_code != OnyxErrorCode.RATE_LIMITED:
            raise
        logger.info("Skipping Slack answer: usage budget reached")
        try:
            respond_in_thread_or_channel(
                client=client,
                channel=channel,
                receiver_ids=target_receiver_ids,
                text=e.detail,
                thread_ts=target_thread_ts,
                send_as_ephemeral=send_as_ephemeral,
            )
        finally:
            if feedback_reminder_id and message_info.sender_id:
                try:
                    client.chat_deleteScheduledMessage(
                        channel=message_info.sender_id,
                        scheduled_message_id=feedback_reminder_id,
                    )
                except Exception:
                    logger.exception(
                        "Unable to delete scheduled feedback reminder after Slack budget reply"
                    )
            if not is_slash_command:
                update_emote_react(
                    emoji=ONYX_BOT_REACT_EMOJI,
                    channel=message_info.channel_to_respond,
                    message_ts=message_info.msg_to_respond,
                    remove=True,
                    client=client,
                )
        return False

    try:
        filters = BaseFilters(
            source_type=None,
            document_set=document_set_names,
            tags=channel_tags or None,
        )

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
        # A new session gets the whole thread as context. A continued session
        # already holds the earlier turns, so it gets only the messages that
        # people posted after the bot's last answer.
        # NOTE: the history never contains the asker's current message, which
        # is the user message of the turn.
        slack_context_str = build_slack_context_str(
            history_messages
            if is_new_session
            else thread_messages_since_last_answer(history_messages),
            channel_name,
        )

        new_message_request = SendMessageRequest(
            message=user_message.message,
            tool_options=ToolOptions(
                preferred=CapabilityEntry(tool_id=preferred_search_tool_id)
                if preferred_search_tool_id is not None
                else None,
                internal_search_filters=filters,
            ),
            file_descriptors=[],
            deep_research=False,
            origin=MessageOrigin.SLACKBOT,
            chat_session_id=chat_session_id,
        )

        answer = _get_slack_answer(
            new_message_request=new_message_request,
            onyx_user=search_user,
            slack_context_str=slack_context_str,
        )

        # If a channel filter was applied but no results were found, override
        # the LLM response to avoid hallucinated answers about unindexed channels
        if (
            channel_tags
            and any(
                call.tool_name == SearchTool.NAME and call.search_docs is not None
                for call in answer.tool_calls
            )
            and not answer.citation_info
            and not answer.top_documents
        ):
            channel_names = ", ".join(f"#{tag.tag_value}" for tag in channel_tags)
            answer.answer = (
                f"No indexed data found for {channel_names}. "
                "This channel may not be indexed, or there may be no messages "
                "matching your query within it."
            )

    except Exception as e:
        logger.exception(
            "Unable to process message - did not successfully answer in %s attempts",
            num_retries,
        )
        if should_respond_with_error_msgs:
            respond_in_thread_or_channel(
                client=client,
                channel=channel,
                receiver_ids=target_receiver_ids,
                text=f"Encountered exception when trying to answer: \n\n```{e}```",
                thread_ts=target_thread_ts,
                send_as_ephemeral=send_as_ephemeral,
            )

        # In case of failures, don't keep the reaction there permanently
        update_emote_react(
            emoji=ONYX_BOT_REACT_EMOJI,
            channel=message_info.channel_to_respond,
            message_ts=message_info.msg_to_respond,
            remove=True,
            client=client,
        )

        return True

    if not is_slash_command:  # Slash commands don't have reactions
        update_emote_react(
            emoji=ONYX_BOT_REACT_EMOJI,
            channel=message_info.channel_to_respond,
            message_ts=message_info.msg_to_respond,
            remove=True,
            client=client,
        )

    if not answer.answer and disable_docs_only_answer:
        logger.notice(
            "Unable to find answer - not responding since the `ONYX_BOT_DISABLE_DOCS_ONLY_ANSWER` env variable is set"
        )
        return True

    only_respond_if_citations = (
        channel_conf
        and "well_answered_postfilter" in channel_conf.get("answer_filters", [])
    )

    if (
        only_respond_if_citations
        and not answer.citation_info
        and not message_info.bypass_filters
        and not message_info.is_thread_follow_up
        and not channel_tags
    ):
        logger.error(
            "Unable to find citations to answer: '%s' - not answering!", answer.answer
        )
        if should_respond_with_error_msgs:
            respond_in_thread_or_channel(
                client=client,
                channel=channel,
                receiver_ids=target_receiver_ids,
                text="Found no citations or quotes when trying to answer.",
                thread_ts=target_thread_ts,
                send_as_ephemeral=send_as_ephemeral,
            )
        return True

    if (
        send_as_ephemeral
        and target_receiver_ids is not None
        and len(target_receiver_ids) == 1
    ):
        offer_ephemeral_publication = True
        skip_ai_feedback = True
    else:
        offer_ephemeral_publication = False
        skip_ai_feedback = False

    all_blocks = build_slack_response_blocks(
        message_info=message_info,
        answer=answer,
        channel_conf=channel_conf,
        feedback_reminder_id=feedback_reminder_id,
        offer_ephemeral_publication=offer_ephemeral_publication,
        skip_ai_feedback=skip_ai_feedback,
    )

    # NOTE(rkuo): Slack has a maximum block list size of 50.
    # we should modify build_slack_response_blocks to respect the max
    # but enforcing the hard limit here is the last resort.
    all_blocks = all_blocks[:50]

    try:
        respond_in_thread_or_channel(
            client=client,
            channel=channel,
            receiver_ids=target_receiver_ids,
            text="Hello! Onyx has some results for you!",
            blocks=all_blocks,
            thread_ts=target_thread_ts,
            # don't unfurl, since otherwise we will have 5+ previews which makes the message very long
            unfurl=False,
            send_as_ephemeral=send_as_ephemeral,
        )

        return False

    except Exception:
        logger.exception(
            "Unable to process message - could not respond in slack in %s attempts",
            num_retries,
        )
        return True
