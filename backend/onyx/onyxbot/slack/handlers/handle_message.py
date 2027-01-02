import datetime
from typing import NamedTuple

from slack_sdk import WebClient
from slack_sdk.errors import SlackApiError
from sqlalchemy.orm import Session

from onyx.auth.users import verify_email_domain, verify_email_is_invited
from onyx.configs.onyxbot_configs import (
    ONYX_BOT_FEEDBACK_REMINDER,
    ONYX_BOT_REACT_EMOJI,
    SLACKBOT_V2_ENABLED,
)
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import AccountType
from onyx.db.models import ChannelConfig, SlackChannelConfig
from onyx.db.user_preferences import activate_user
from onyx.db.users import add_slack_user_if_not_exists, get_user_by_email
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.onyxbot.slack.blocks import get_feedback_reminder_blocks
from onyx.onyxbot.slack.handlers.handle_agent_answer import handle_agent_answer
from onyx.onyxbot.slack.handlers.handle_regular_answer import handle_regular_answer
from onyx.onyxbot.slack.handlers.handle_standard_answers import handle_standard_answers
from onyx.onyxbot.slack.models import SlackMessageInfo
from onyx.onyxbot.slack.utils import (
    fetch_slack_user_ids_from_emails,
    fetch_user_ids_from_groups,
    respond_in_thread_or_channel,
    update_emote_react,
)
from onyx.server.security.store import get_security_settings
from onyx.utils.logger import setup_logger
from onyx.utils.variable_functionality import fetch_ee_implementation_or_noop
from shared_configs.configs import SLACK_CHANNEL_ID
from shared_configs.contextvars import get_current_tenant_id

logger = setup_logger()

_SEAT_LIMIT_TEXT = (
    "We weren't able to respond because your organization "
    "has reached its user seat limit. Please contact your "
    "Onyx administrator to add more seats."
)


class _Denial(NamedTuple):
    """A refusal to answer, sent to Slack after the database session closes."""

    log_msg: str
    text: str
    ephemeral: bool = False


def send_msg_ack_to_user(details: SlackMessageInfo, client: WebClient) -> None:
    if details.is_slash_command and details.sender_id:
        respond_in_thread_or_channel(
            client=client,
            channel=details.channel_to_respond,
            thread_ts=details.msg_to_respond,
            receiver_ids=[details.sender_id],
            text="Hi, we're evaluating your query :face_with_monocle:",
        )
        return

    if SLACKBOT_V2_ENABLED:
        return
    update_emote_react(
        emoji=ONYX_BOT_REACT_EMOJI,
        channel=details.channel_to_respond,
        message_ts=details.msg_to_respond,
        remove=False,
        client=client,
    )


def schedule_feedback_reminder(
    details: SlackMessageInfo, include_followup: bool, client: WebClient
) -> str | None:
    logger = setup_logger(extra={SLACK_CHANNEL_ID: details.channel_to_respond})

    if not ONYX_BOT_FEEDBACK_REMINDER:
        logger.info("Scheduled feedback reminder disabled...")
        return None

    try:
        permalink = client.chat_getPermalink(
            channel=details.channel_to_respond,
            message_ts=details.msg_to_respond,  # ty: ignore[invalid-argument-type]
        )
    except SlackApiError as e:
        logger.error("Unable to generate the feedback reminder permalink: %s", e)
        return None

    now = datetime.datetime.now(datetime.UTC)
    future = now + datetime.timedelta(minutes=ONYX_BOT_FEEDBACK_REMINDER)

    try:
        response = client.chat_scheduleMessage(
            channel=details.sender_id,  # ty: ignore[invalid-argument-type]
            post_at=int(future.timestamp()),
            blocks=[
                get_feedback_reminder_blocks(
                    thread_link=permalink.data[  # ty: ignore[invalid-argument-type]
                        "permalink"
                    ],
                    include_followup=include_followup,
                )
            ],
            text="",
        )
        logger.info("Scheduled feedback reminder configured")
        return response.data[  # ty: ignore[invalid-argument-type]
            "scheduled_message_id"
        ]
    except SlackApiError as e:
        logger.error("Unable to generate the feedback reminder message: %s", e)
        return None


def remove_scheduled_feedback_reminder(
    client: WebClient, channel: str | None, msg_id: str
) -> None:
    logger = setup_logger(extra={SLACK_CHANNEL_ID: channel})

    try:
        client.chat_deleteScheduledMessage(
            channel=channel,  # ty: ignore[invalid-argument-type]
            scheduled_message_id=msg_id,
        )
        logger.info("Scheduled feedback reminder deleted")
    except SlackApiError as e:
        if e.response["error"] == "invalid_scheduled_message_id":
            logger.info(
                "Unable to delete the scheduled message. It must have already been posted"
            )


def _resolve_allowlist_user_ids(
    channel_conf: ChannelConfig | None,
    client: WebClient,
) -> tuple[list[str] | None, list[str]]:
    """Resolve `respond_member_group_list` (emails + group names) to Slack user IDs.

    Returns (resolved_user_ids, missing_entries). `resolved_user_ids` is `None`
    when no allowlist is configured, meaning the bot has no invocation gate or
    response-visibility scope for the channel.
    """
    allowlist = (channel_conf or {}).get("respond_member_group_list") or None
    if not allowlist:
        return None, []

    user_ids, missing_ids = fetch_slack_user_ids_from_emails(allowlist, client)
    group_user_ids, missing = fetch_user_ids_from_groups(missing_ids, client)
    resolved = list(set(user_ids + group_user_ids))
    return resolved, missing


def is_ignored_by_channel_config(
    channel_conf: ChannelConfig,
    *,
    bypass_filters: bool,
    is_bot_dm: bool,
    is_thread_follow_up: bool,
) -> bool:
    # Only default config can be disabled.
    # If channel config is disabled, bot should not respond to this message (including DMs)
    if channel_conf.get("disabled"):
        logger.info("Skipping message: OnyxBot is disabled for this channel")
        return True

    if is_thread_follow_up:
        if channel_conf.get("require_tag_in_threads") or channel_conf.get(
            "is_ephemeral"
        ):
            logger.info(
                "Skipping message: thread follow-ups need a tag in this channel"
            )
            return True
        return False

    # If bot should only respond to tags and is not tagged nor in a DM, skip message
    if channel_conf.get("respond_tag_only") and not bypass_filters and not is_bot_dm:
        logger.info("Skipping message: OnyxBot only responds to tags in this channel")
        return True

    return False


def handle_message(
    message_info: SlackMessageInfo,
    slack_channel_config: SlackChannelConfig,
    client: WebClient,
    feedback_reminder_id: str | None = None,
    skip_standard_answers: bool = False,
) -> bool:
    """Potentially respond to the user message depending on filters and if an answer was generated

    Returns True if need to respond with an additional message to the user(s) after this
    function is finished. True indicates an unexpected failure that needs to be communicated
    Query thrown out by filters due to config does not count as a failure that should be notified
    Onyx failing to answer/retrieve docs does count and should be notified
    """
    channel = message_info.channel_to_respond

    logger = setup_logger(extra={SLACK_CHANNEL_ID: channel})

    messages = message_info.thread_messages
    sender_id = message_info.sender_id
    bypass_filters = message_info.bypass_filters
    is_slash_command = message_info.is_slash_command

    channel_conf: ChannelConfig | None = (
        slack_channel_config.channel_config
        if slack_channel_config and slack_channel_config.channel_config
        else None
    )

    if channel_conf is not None and is_ignored_by_channel_config(
        channel_conf,
        bypass_filters=bypass_filters,
        is_bot_dm=message_info.is_bot_dm,
        is_thread_follow_up=message_info.is_thread_follow_up,
    ):
        return False
    skip_question_filters = bypass_filters or message_info.is_thread_follow_up

    allowed_user_ids, missing_allowlist_entries = _resolve_allowlist_user_ids(
        channel_conf, client
    )
    if missing_allowlist_entries:
        logger.warning(
            "Failed to find these users/groups in respond_member_group_list: %s",
            missing_allowlist_entries,
        )
        if allowed_user_ids is not None and not allowed_user_ids:
            # Allowlist is configured but every entry failed to resolve — bot is
            # silent to everyone until lookups recover. Surface at ERROR so it
            # alerts instead of hiding in WARN noise.
            logger.error(
                "respond_member_group_list is configured but no entries resolved; "
                "OnyxBot will be silent in this channel until lookups recover"
            )

    # Invocation gate: drop non-allowlisted senders before emitting telemetry or
    # creating a Slack-user account row (which would consume a license seat).
    # Applies even to direct @-tags / DMs — this is a license-seat gate, not a
    # content filter.
    if allowed_user_ids is not None and (
        sender_id is None or sender_id not in allowed_user_ids
    ):
        logger.info(
            "Skipping message: sender %s is not in respond_member_group_list",
            sender_id,
        )
        return False

    if channel_conf:
        if not skip_question_filters and "answer_filters" in channel_conf:
            if (
                "questionmark_prefilter" in channel_conf["answer_filters"]
                and "?" not in messages[-1].message
            ):
                logger.info(
                    "Skipping message since it does not contain a question mark"
                )
                return False

        logger.info(
            "Found slack bot config for channel. Validity checks enabled: %s",
            channel_conf.get("answer_filters", "NA"),
        )

    send_to: list[str] | None = allowed_user_ids

    # If configured to respond to team members only, then cannot be used with a /OnyxBot command
    # which would just respond to the sender
    if send_to and is_slash_command:
        if sender_id:
            respond_in_thread_or_channel(
                client=client,
                channel=channel,
                receiver_ids=[sender_id],
                text="The OnyxBot slash command is not enabled for this channel",
                thread_ts=None,
            )
        return False

    try:
        send_msg_ack_to_user(message_info, client)
    except SlackApiError as e:
        logger.error("Was not able to react to user message due to: %s", e)

    def _deny(log_msg: str, text: str, ephemeral: bool = False) -> bool:
        """Tell the sender the bot will not respond. Always returns False."""
        logger.info(log_msg)
        respond_in_thread_or_channel(
            client=client,
            channel=channel,
            thread_ts=message_info.msg_to_respond,
            # Ephemeral for denials about the sender, so they never post
            # publicly in the channel.
            receiver_ids=(
                [message_info.sender_id]
                if ephemeral and message_info.sender_id
                else None
            ),
            text=text,
        )
        return False

    denial: _Denial | None = None
    if message_info.email:
        with get_session_with_current_tenant() as db_session:
            existing_user = get_user_by_email(message_info.email, db_session)

            # True when this message provisions an account (new user or
            # EXT_PERM_USER promotion). Read before add_slack_user_if_not_exists
            # promotes in place, else the cache invalidation below is skipped.
            provisions_account: bool = existing_user is None or (
                existing_user.account_type == AccountType.EXT_PERM_USER
            )

            # Invite-only and email-domain policies gate provisioning like any
            # self-serve signup (JWT and OAuth pair the same checks). BOT
            # accounts were provisioned by the bot itself, never re-checked.
            if provisions_account:
                try:
                    verify_email_is_invited(message_info.email)
                    verify_email_domain(
                        message_info.email,
                        valid_email_domains=get_security_settings().valid_email_domains,
                    )
                except OnyxError as e:
                    if e.error_code not in (
                        OnyxErrorCode.UNAUTHORIZED,
                        OnyxErrorCode.INVALID_INPUT,
                    ):
                        raise
                    denial = _Denial(
                        "Blocked Slack-bot provisioning of "
                        f"{message_info.email}: {e.detail}",
                        (
                            "We weren't able to respond because this workspace "
                            "is invite-only and your email has not been "
                            "invited. Please ask your Onyx administrator for "
                            "an invite."
                            if e.error_code == OnyxErrorCode.UNAUTHORIZED
                            else "We weren't able to respond because your email "
                            "address is not allowed in this workspace. Please "
                            "contact your Onyx administrator."
                        ),
                        ephemeral=True,
                    )

            if denial is None:
                if existing_user is None:
                    # New user — check seat availability before creating
                    check_seat_fn = fetch_ee_implementation_or_noop(
                        "onyx.db.license",
                        "check_seat_availability",
                        None,
                    )
                    # noop returns None when called; real function returns SeatAvailabilityResult
                    seat_result = check_seat_fn(db_session=db_session)
                    if seat_result is not None and not seat_result.available:
                        denial = _Denial(
                            "Blocked new Slack user "
                            f"{message_info.email}: {seat_result.error_message}",
                            (
                                "We weren't able to respond because your organization "
                                "has reached its user seat limit. Since this is your "
                                "first time interacting with the bot, a new account "
                                "could not be created for you. Please contact your "
                                "Onyx administrator to add more seats."
                            ),
                        )

                elif (
                    not existing_user.is_active
                    and existing_user.account_type == AccountType.BOT
                ):
                    acquire_lock_fn = fetch_ee_implementation_or_noop(
                        "onyx.db.license",
                        "acquire_seat_lock",
                        None,
                    )
                    check_seat_fn = fetch_ee_implementation_or_noop(
                        "onyx.db.license",
                        "check_seat_availability",
                        None,
                    )
                    acquire_lock_fn(db_session, get_current_tenant_id())
                    seat_result = check_seat_fn(db_session=db_session)
                    if seat_result is not None and not seat_result.available:
                        denial = _Denial(
                            "Blocked inactive Slack user "
                            f"{message_info.email}: {seat_result.error_message}",
                            (
                                "We weren't able to respond because your organization "
                                "has reached its user seat limit. Your account is "
                                "currently deactivated and cannot be reactivated "
                                "until more seats are available. Please contact "
                                "your Onyx administrator."
                            ),
                        )
                    else:
                        activate_user(existing_user, db_session)
                        invalidate_license_cache_fn = fetch_ee_implementation_or_noop(
                            "onyx.db.license",
                            "invalidate_license_cache",
                            None,
                        )
                        invalidate_license_cache_fn()
                        logger.info(
                            "Reactivated inactive Slack user %s", message_info.email
                        )

                elif existing_user.account_type == AccountType.EXT_PERM_USER:
                    # Pre-check so the user gets a Slack-side message; the
                    # locked enforcer below is defense-in-depth.
                    check_seat_fn = fetch_ee_implementation_or_noop(
                        "onyx.db.license",
                        "check_seat_availability",
                        None,
                    )
                    seat_result = check_seat_fn(db_session=db_session)
                    if seat_result is not None and not seat_result.available:
                        denial = _Denial(
                            "Blocked Slack-bot promotion of "
                            f"{message_info.email}: {seat_result.error_message}",
                            _SEAT_LIMIT_TEXT,
                        )

            def _slack_seat_enforcer(session: Session, seats_needed: int) -> None:
                acquire_lock_fn = fetch_ee_implementation_or_noop(
                    "onyx.db.license",
                    "acquire_seat_lock",
                    None,
                )
                check_fn = fetch_ee_implementation_or_noop(
                    "onyx.db.license",
                    "check_seat_availability",
                    None,
                )
                acquire_lock_fn(session, get_current_tenant_id())
                result = check_fn(session, seats_needed=seats_needed)
                if result is not None and not result.available:
                    raise OnyxError(
                        OnyxErrorCode.SEAT_LIMIT_EXCEEDED, result.error_message
                    )

            if denial is None:
                try:
                    add_slack_user_if_not_exists(
                        db_session,
                        message_info.email,
                        enforce_seat_check=_slack_seat_enforcer,
                    )
                except OnyxError as e:
                    if e.error_code != OnyxErrorCode.SEAT_LIMIT_EXCEEDED:
                        raise
                    denial = _Denial(
                        "Blocked Slack-bot user creation/promotion for "
                        f"{message_info.email}: {e.detail}",
                        _SEAT_LIMIT_TEXT,
                    )
                else:
                    if provisions_account:
                        invalidate_fn = fetch_ee_implementation_or_noop(
                            "onyx.db.license",
                            "invalidate_license_cache",
                            None,
                        )
                        invalidate_fn()

    if denial is not None:
        log_msg, text, ephemeral = denial
        return _deny(log_msg, text, ephemeral=ephemeral)

    # first check if we need to respond with a standard answer
    # standard answers should be published in a thread
    used_standard_answer = not skip_standard_answers and handle_standard_answers(
        message_info=message_info,
        receiver_ids=send_to,
        slack_channel_config=slack_channel_config,
        logger=logger,
        client=client,
    )
    if used_standard_answer:
        return False

    if SLACKBOT_V2_ENABLED:
        return handle_agent_answer(
            message_info=message_info,
            slack_channel_config=slack_channel_config,
            receiver_ids=send_to,
            client=client,
            channel=channel,
            logger=logger,
        )

    issue_with_regular_answer = handle_regular_answer(
        message_info=message_info,
        slack_channel_config=slack_channel_config,
        receiver_ids=send_to,
        client=client,
        channel=channel,
        logger=logger,
        feedback_reminder_id=feedback_reminder_id,
    )
    return issue_with_regular_answer
