from typing import Any, cast

from slack_sdk.errors import SlackApiError
from slack_sdk.socket_mode.request import SocketModeRequest

from onyx.auth.users import get_anonymous_user
from onyx.cache.factory import get_cache_backend
from onyx.chat.chat_processing_checker import stop_current_turn
from onyx.configs.constants import DEFAULT_PERSONA_ID
from onyx.connectors.slack.utils import expert_info_from_slack_id
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.models import StarterMessage
from onyx.db.persona import get_persona_by_id
from onyx.db.users import get_user_by_email
from onyx.onyxbot.slack.config import get_slack_channel_config_for_bot_and_channel
from onyx.onyxbot.slack.thread_turn import bot_thread_session_ids
from onyx.onyxbot.slack.utils import (
    TenantSocketModeClient,
    bot_user_info_fetcher,
    get_channel_name_from_id,
)
from onyx.utils.logger import setup_logger

logger = setup_logger()

# Slack shows at most four suggested prompts.
_MAX_PROMPTS = 4


def _starter_messages(
    client: TenantSocketModeClient, channel_id: str, slack_user_id: str
) -> list[StarterMessage]:
    channel_name, _ = get_channel_name_from_id(
        client=client.web_client, channel_id=channel_id
    )
    expert_info = expert_info_from_slack_id(
        slack_user_id, bot_user_info_fetcher(client.web_client), user_cache={}
    )
    email = expert_info.email if expert_info else None
    with get_session_with_current_tenant() as db_session:
        config = get_slack_channel_config_for_bot_and_channel(
            db_session=db_session,
            slack_bot_id=client.slack_bot_id,
            channel_name=channel_name,
        )
        if config.channel_config.get("disabled"):
            return []
        user = (get_user_by_email(email, db_session) if email else None) or (
            get_anonymous_user()
        )
        try:
            persona = get_persona_by_id(
                persona_id=config.persona_id or DEFAULT_PERSONA_ID,
                user=user,
                db_session=db_session,
                is_for_edit=False,
            )
        except ValueError:
            return []
        return list(persona.starter_messages or [])


def _suggest_prompts(
    client: TenantSocketModeClient,
    channel_id: str,
    slack_user_id: str,
    thread_ts: str | None,
) -> None:
    starters = _starter_messages(client, channel_id, slack_user_id)
    if not starters:
        return
    try:
        client.web_client.assistant_threads_setSuggestedPrompts(
            channel_id=channel_id,
            thread_ts=thread_ts,
            prompts=[
                {"title": starter.name, "message": starter.message}
                for starter in starters[:_MAX_PROMPTS]
            ],
        )
    except SlackApiError as e:
        logger.info("Slack refused the suggested prompts: %s", e.response.get("error"))


def handle_assistant_thread_started(
    req: SocketModeRequest, client: TenantSocketModeClient
) -> None:
    """A new thread in the AI app pane of an app with `assistant_view`."""
    thread = cast(dict[str, Any], req.payload["event"]["assistant_thread"])
    _suggest_prompts(
        client, thread["channel_id"], thread["user_id"], thread["thread_ts"]
    )


def handle_app_home_opened(
    req: SocketModeRequest, client: TenantSocketModeClient
) -> None:
    """The Messages tab of an app with `agent_view`. Its prompts sit at the top
    of the tab, so they take no thread."""
    event = cast(dict[str, Any], req.payload["event"])
    if event.get("tab") == "messages":
        _suggest_prompts(client, event["channel"], event["user"], None)


def handle_agent_session_stopped(
    req: SocketModeRequest, client: TenantSocketModeClient
) -> None:
    """Slack's Stop button: stop every answer running in the thread. Anyone who
    can see the thread can stop it, as anyone in it can steer it. Each
    stopped turn clears its own status."""
    event = cast(dict[str, Any], req.payload["event"])
    channel_id: str = event["channel"]
    thread_ts: str = event["thread_ts"]
    chat_session_ids = bot_thread_session_ids(
        client.slack_bot_id, channel_id, thread_ts
    )
    cache = get_cache_backend()
    for chat_session_id in chat_session_ids:
        stop_current_turn(chat_session_id, cache)
    logger.info(
        "Slack Stop: channel=%s thread=%s user=%s sessions=%d",
        channel_id,
        thread_ts,
        event.get("user"),
        len(chat_session_ids),
    )
    # A thread with no running turn would stay "processing" until Slack's
    # one-hour timeout.
    try:
        client.web_client.agents_sessions_setStatus(
            channel_id=channel_id, thread_ts=thread_ts, status="active"
        )
    except SlackApiError as e:
        logger.info("Slack refused the session status: %s", e.response.get("error"))
