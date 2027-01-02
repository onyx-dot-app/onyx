import os
import signal
import sys
import threading
import time
from collections.abc import Callable
from contextvars import Token
from functools import partial
from threading import Event
from types import FrameType
from typing import Any, Dict, cast

import psycopg2.errors
from prometheus_client import Gauge, start_http_server
from slack_sdk import WebClient
from slack_sdk.errors import SlackApiError
from slack_sdk.http_retry import (
    ConnectionErrorRetryHandler,
    RateLimitErrorRetryHandler,
    RetryHandler,
)
from slack_sdk.socket_mode.request import SocketModeRequest
from slack_sdk.socket_mode.response import SocketModeResponse
from slack_sdk.webhook import WebhookClient
from sqlalchemy.exc import ProgrammingError

from onyx.cache.factory import get_cache_backend
from onyx.cache.interface import CacheLock, CacheLockLostError
from onyx.configs.app_configs import DEV_MODE, POD_NAME, POD_NAMESPACE
from onyx.configs.constants import MessageType, OnyxRedisLocks
from onyx.configs.onyxbot_configs import (
    NOTIFY_SLACKBOT_NO_ANSWER,
    SLACKBOT_V2_ENABLED,
)
from onyx.configs.slack_configs import SLACK_API_URL
from onyx.connectors.slack.utils import expert_info_from_slack_id
from onyx.db.engine.sql_engine import (
    SqlEngine,
    get_session_with_current_tenant,
    get_session_with_tenant,
)
from onyx.db.engine.tenant_utils import get_all_tenant_ids
from onyx.db.models import SlackBot, SlackChannelConfig
from onyx.db.search_settings import get_current_search_settings
from onyx.db.slack_bot import fetch_slack_bot_or_none, fetch_slack_bots
from onyx.key_value_store.interface import KvKeyNotFoundError
from onyx.natural_language_processing.search_nlp_models import (
    EmbeddingModel,
    warm_up_bi_encoder,
)
from onyx.onyxbot.slack.config import (
    MAX_TENANTS_PER_POD,
    TENANT_ACQUISITION_INTERVAL,
    TENANT_HEARTBEAT_EXPIRATION,
    TENANT_HEARTBEAT_INTERVAL,
    TENANT_LOCK_EXPIRATION,
    get_slack_channel_config_for_bot_and_channel,
)
from onyx.onyxbot.slack.constants import (
    ASK_ONYX_SHORTCUT_CALLBACK_ID,
    DISLIKE_BLOCK_ACTION_ID,
    FEEDBACK_DOC_BUTTON_BLOCK_ACTION_ID,
    FOLLOWUP_BUTTON_ACTION_ID,
    FOLLOWUP_BUTTON_RESOLVED_ACTION_ID,
    GENERATE_ANSWER_BUTTON_ACTION_ID,
    IMMEDIATE_RESOLVED_BUTTON_ACTION_ID,
    KEEP_TO_YOURSELF_ACTION_ID,
    LIKE_BLOCK_ACTION_ID,
    SHOW_EVERYONE_ACTION_ID,
    TOOL_QUESTION_OPTION_ACTION_ID,
    VIEW_DOC_FEEDBACK_ID,
)
from onyx.onyxbot.slack.handlers.handle_assistant import (
    handle_agent_session_stopped,
    handle_app_home_opened,
    handle_assistant_thread_started,
)
from onyx.onyxbot.slack.handlers.handle_buttons import (
    handle_doc_feedback_button,
    handle_followup_button,
    handle_followup_resolved_button,
    handle_generate_answer_button,
    handle_publish_ephemeral_message_button,
    handle_slack_feedback,
)
from onyx.onyxbot.slack.handlers.handle_message import (
    handle_message,
    is_ignored_by_channel_config,
    remove_scheduled_feedback_reminder,
    schedule_feedback_reminder,
)
from onyx.onyxbot.slack.handlers.handle_tool_cards import (
    TOOL_APPROVAL_ACTION_CHOICES,
    handle_tool_approval_button,
    handle_tool_question_button,
)
from onyx.onyxbot.slack.models import (
    SlackContext,
    SlackFile,
    SlackMessageInfo,
    ThreadMessage,
)
from onyx.onyxbot.slack.thread_turn import bot_is_in_thread
from onyx.onyxbot.slack.utils import (
    TenantSocketModeClient,
    bot_user_info_fetcher,
    check_message_limit,
    decompose_action_id,
    fetch_user_semantic_id_from_id,
    get_channel_from_id,
    get_channel_type,
    get_onyx_bot_auth_ids,
    read_slack_thread,
    recall_channel_name,
    remember_channel_name,
    remove_onyx_bot_tag,
    respond_in_thread_or_channel,
)
from onyx.server.manage.models import SlackBotTokens
from onyx.tracing.setup import setup_tracing
from onyx.utils.encryption import validate_encryption_configuration
from onyx.utils.fleet_telemetry import start_telemetry
from onyx.utils.logger import setup_logger
from onyx.utils.variable_functionality import (
    fetch_ee_implementation_or_noop,
    set_is_ee_if_available,
)
from shared_configs.configs import (
    DISALLOWED_SLACK_BOT_TENANT_LIST,
    IS_PLAYGROUND,
    MODEL_SERVER_HOST,
    MODEL_SERVER_PORT,
    POSTGRES_DEFAULT_SCHEMA,
    SLACK_CHANNEL_ID,
)
from shared_configs.contextvars import (
    CURRENT_TENANT_ID_CONTEXTVAR,
    get_current_tenant_id,
)

logger = setup_logger()

active_tenants_gauge = Gauge(
    "active_tenants",
    "Number of active tenants handled by this pod",
    ["namespace", "pod"],
)

# In rare cases, some users have been experiencing a massive amount of trivial messages coming through
# to the Slack Bot with trivial messages. Adding this to avoid exploding LLM costs while we track down
# the cause.
_SLACK_GREETINGS_TO_IGNORE = {
    "Welcome back!",
    "It's going to be a great day.",
    "Salutations!",
    "Greetings!",
    "Feeling great!",
    "Hi there",
    ":wave:",
}

_OFFICIAL_SLACKBOT_USER_ID = "USLACKBOT"

_EXCLUDED_SLACK_PAYLOAD_FIELDS = {"text", "blocks"}


class SlackbotHandler:
    def __init__(self) -> None:
        logger.info("Initializing SlackbotHandler")
        self.tenant_ids: set[str] = set()
        self.socket_clients: Dict[tuple[str, int], TenantSocketModeClient] = {}
        self.slack_bot_tokens: Dict[tuple[str, int], SlackBotTokens] = {}

        # Store Redis lock objects here so we can release them properly
        self.redis_locks: Dict[str, CacheLock] = {}

        self.running = True
        self.pod_id = os.environ.get("HOSTNAME", "unknown_pod")
        self._shutdown_event = Event()

        self._lock = threading.Lock()

        logger.info("Pod ID: %s", self.pod_id)

        # Set up signal handlers for graceful shutdown
        signal.signal(signal.SIGTERM, self.shutdown)
        signal.signal(signal.SIGINT, self.shutdown)
        logger.info("Signal handlers registered")

        logger.info("Starting Prometheus metrics server")
        start_http_server(8000)
        logger.info("Prometheus metrics server started")

        logger.info("Starting background threads")
        self.acquire_thread = threading.Thread(
            target=self.acquire_tenants_loop, daemon=True
        )
        self.heartbeat_thread = threading.Thread(
            target=self.heartbeat_loop, daemon=True
        )

        self.acquire_thread.start()
        self.heartbeat_thread.start()

        logger.info("Background threads started")

    def acquire_tenants_loop(self) -> None:
        while not self._shutdown_event.is_set():
            try:
                self.acquire_tenants()

                # After we finish acquiring and managing Slack bots,
                # set the gauge to the number of active tenants (those with Slack bots).
                active_tenants_gauge.labels(namespace=POD_NAMESPACE, pod=POD_NAME).set(
                    len(self.tenant_ids)
                )
                logger.debug(
                    "Current active tenants with Slack bots: %s", len(self.tenant_ids)
                )
            except Exception as e:
                logger.exception("Error in Slack acquisition: %s", e)
            self._shutdown_event.wait(timeout=TENANT_ACQUISITION_INTERVAL)

    def heartbeat_loop(self) -> None:
        """This heartbeats into redis.

        NOTE(rkuo): this is not thread-safe with acquire_tenants_loop and will
        occasionally exception. Fix it!
        """
        while not self._shutdown_event.is_set():
            try:
                with self._lock:
                    tenant_ids = self.tenant_ids.copy()

                SlackbotHandler.send_heartbeats(self.pod_id, tenant_ids)
                logger.debug("Sent heartbeats for %s active tenants", len(tenant_ids))
            except Exception as e:
                logger.exception("Error in heartbeat loop: %s", e)
            self._shutdown_event.wait(timeout=TENANT_HEARTBEAT_INTERVAL)

    def _manage_clients_per_tenant(self, tenant_id: str, bot: SlackBot) -> None:
        """
        - If the tokens are missing or empty, close the socket client and remove them.
        - If the tokens have changed, close the existing socket client and reconnect.
        - If the tokens are new, warm up the model and start a new socket client.
        """
        tenant_bot_pair = (tenant_id, bot.id)

        # If the tokens are missing or empty, close the socket client and remove them.
        if not bot.bot_token or not bot.app_token:
            logger.debug(
                "No Slack bot tokens found for tenant=%s, bot %s", tenant_id, bot.id
            )
            self._drop_bot(tenant_id, bot.id)
            return

        slack_bot_tokens = SlackBotTokens(
            bot_token=bot.bot_token.get_value(apply_mask=False),
            app_token=bot.app_token.get_value(apply_mask=False),
        )

        tokens_exist = tenant_bot_pair in self.slack_bot_tokens
        tokens_changed = (
            tokens_exist and slack_bot_tokens != self.slack_bot_tokens[tenant_bot_pair]
        )
        if not tokens_exist or tokens_changed:
            if tokens_exist:
                logger.info(
                    "Slack Bot tokens changed for tenant=%s, bot %s; reconnecting",
                    tenant_id,
                    bot.id,
                )
            else:
                with get_session_with_current_tenant() as db_session:
                    embedding_model = EmbeddingModel.from_db_model(
                        search_settings=get_current_search_settings(db_session),
                        server_host=MODEL_SERVER_HOST,
                        server_port=MODEL_SERVER_PORT,
                    )
                warm_up_bi_encoder(embedding_model=embedding_model)

            # Dropped before the start, so a failed start cannot leave the old
            # client mapped as live.
            self._drop_bot(tenant_id, bot.id)
            # Stored before the start, so a failed start waits for a token change
            # instead of retrying every cycle.
            self.slack_bot_tokens[tenant_bot_pair] = slack_bot_tokens

            socket_client = self.start_socket_client(
                bot.id, tenant_id, slack_bot_tokens
            )
            if socket_client:
                # Ensure tenant is tracked as active
                self.socket_clients[tenant_id, bot.id] = socket_client

                logger.info(
                    "Started SocketModeClient: tenant_id=%r socket_client.bot_name=%r bot.id=%r",
                    tenant_id,
                    socket_client.bot_name,
                    bot.id,
                )

            self.tenant_ids.add(tenant_id)

    def acquire_tenants(self) -> None:
        """
        - Attempt to acquire a Redis lock for each tenant.
        - If acquired, check if that tenant actually has Slack bots.
        - If yes, store them in self.tenant_ids and manage the socket connections.
        - If a tenant in self.tenant_ids no longer has Slack bots, remove it (and release the lock in this scope).
        """

        token: Token[str | None]

        # tenants that are disabled (e.g. their trial is over and haven't subscribed)
        # for non-cloud, this will return an empty set
        gated_tenants = fetch_ee_implementation_or_noop(
            "onyx.server.tenants.product_gating",
            "get_gated_tenants",
            set(),
        )()
        all_active_tenants = [
            tenant_id
            for tenant_id in get_all_tenant_ids()
            if tenant_id not in gated_tenants
        ]

        for tenant_id in all_active_tenants:
            if (
                DISALLOWED_SLACK_BOT_TENANT_LIST is not None
                and tenant_id in DISALLOWED_SLACK_BOT_TENANT_LIST
            ):
                logger.debug("Tenant %s is disallowed; skipping.", tenant_id)
                continue

            if tenant_id in self.tenant_ids:
                continue

            # Respect max tenant limit per pod
            if len(self.tenant_ids) >= MAX_TENANTS_PER_POD:
                logger.info(
                    "Max tenants per pod reached, not acquiring more: MAX_TENANTS_PER_POD=%r",
                    MAX_TENANTS_PER_POD,
                )
                break

            # Acquire a cache lock (non-blocking). The shutdown event releases it
            # on an arbitrary thread, which a cache lock allows.
            rlock: CacheLock = get_cache_backend(tenant_id=tenant_id).lock(
                OnyxRedisLocks.SLACK_BOT_LOCK,
                timeout=TENANT_LOCK_EXPIRATION,
            )
            lock_acquired = rlock.acquire(blocking=False)

            if not lock_acquired and not DEV_MODE:
                logger.debug(
                    "Another pod holds the lock for tenant %s, skipping.", tenant_id
                )
                continue

            if lock_acquired:
                logger.debug("Acquired lock for tenant %s.", tenant_id)
                self.redis_locks[tenant_id] = rlock
            else:
                logger.debug(
                    "Running in DEV_MODE. Not enforcing lock for %s.", tenant_id
                )

            token = CURRENT_TENANT_ID_CONTEXTVAR.set(
                tenant_id or POSTGRES_DEFAULT_SCHEMA
            )
            try:
                with get_session_with_tenant(tenant_id=tenant_id) as db_session:
                    bots: list[SlackBot] = []
                    try:
                        bots = list(fetch_slack_bots(db_session=db_session))
                    except KvKeyNotFoundError:
                        pass
                    except ProgrammingError as e:
                        # SQLAlchemy wraps psycopg2 errors; UndefinedTable is
                        # expected when a pre-provisioned tenant's slack_bot
                        # migration has not completed yet.
                        if isinstance(e.orig, psycopg2.errors.UndefinedTable):
                            logger.warning(
                                "Tenant %s missing slack_bot table (likely mid-provisioning); will retry next cycle.",
                                tenant_id,
                            )
                        else:
                            logger.exception(
                                "Error fetching Slack bots for tenant %s: %s",
                                tenant_id,
                                e,
                            )
                    except Exception as e:
                        logger.exception(
                            "Error fetching Slack bots for tenant %s: %s", tenant_id, e
                        )

                if bots:
                    self.tenant_ids.add(tenant_id)
                    for bot in bots:
                        self._manage_clients_per_tenant(tenant_id=tenant_id, bot=bot)
                else:
                    # If no Slack bots, release lock immediately (unless in DEV_MODE)
                    if lock_acquired and not DEV_MODE:
                        rlock.release()
                        del self.redis_locks[tenant_id]
                    logger.debug(
                        "No Slack bots for tenant %s; lock released (if held).",
                        tenant_id,
                    )
            except Exception:
                # Setup failed before the tenant was registered, so no later pass
                # releases its lock. A cache lock may never expire: release it now.
                if tenant_id not in self.tenant_ids:
                    orphaned = self.redis_locks.pop(tenant_id, None)
                    if orphaned is not None:
                        try:
                            orphaned.release()
                        except Exception:
                            logger.warning(
                                "Error releasing lock for tenant %s", tenant_id
                            )
                raise
            finally:
                CURRENT_TENANT_ID_CONTEXTVAR.reset(token)

        for tenant_id in list(self.tenant_ids):
            if tenant_id in gated_tenants:
                logger.info(
                    "Tenant %s is now gated (suspended). Disconnecting.", tenant_id
                )
                self._remove_tenant(tenant_id)
                if tenant_id in self.redis_locks and not DEV_MODE:
                    try:
                        self.redis_locks[tenant_id].release()
                    except CacheLockLostError:
                        # Expected: lock expired or was stolen; nothing to release.
                        pass
                    except Exception as e:
                        logger.warning(
                            "Error releasing lock for gated tenant %s: %s", tenant_id, e
                        )
                    finally:
                        self.redis_locks.pop(tenant_id, None)
                continue

            token = CURRENT_TENANT_ID_CONTEXTVAR.set(
                tenant_id or POSTGRES_DEFAULT_SCHEMA
            )

            try:
                with get_session_with_current_tenant() as db_session:
                    try:
                        bots = list(fetch_slack_bots(db_session=db_session))
                    except KvKeyNotFoundError:
                        bots = []
                    except ProgrammingError as e:
                        if isinstance(e.orig, psycopg2.errors.UndefinedTable):
                            logger.warning(
                                "Tenant %s missing slack_bot table (likely mid-provisioning); will retry next cycle.",
                                tenant_id,
                            )
                        else:
                            logger.exception(
                                "Error handling tenant %s: %s", tenant_id, e
                            )
                        bots = []
                    except Exception as e:
                        logger.exception("Error handling tenant %s: %s", tenant_id, e)
                        bots = []

                if not bots:
                    logger.info(
                        "Tenant %s no longer has Slack bots. Removing.", tenant_id
                    )
                    self._remove_tenant(tenant_id)

                    if tenant_id in self.redis_locks and not DEV_MODE:
                        try:
                            self.redis_locks[tenant_id].release()
                            logger.info("Released lock for tenant %s", tenant_id)
                        except CacheLockLostError:
                            pass
                        except Exception as e:
                            logger.warning(
                                "Error releasing lock for tenant %s: %s",
                                tenant_id,
                                e,
                            )
                        finally:
                            self.redis_locks.pop(tenant_id, None)
                else:
                    self._drop_stale_bots(
                        tenant_id=tenant_id,
                        live_bot_ids={bot.id for bot in bots},
                    )
                    for bot in bots:
                        self._manage_clients_per_tenant(tenant_id=tenant_id, bot=bot)
            finally:
                CURRENT_TENANT_ID_CONTEXTVAR.reset(token)

    @staticmethod
    def _discard_client(
        client: TenantSocketModeClient, tenant_id: str, slack_bot_id: int
    ) -> None:
        """
        Close a client, and stop its workers directly if `close()` raises.

        `close()` disconnects before it stops the workers, so a raised disconnect
        leaves them reading and acking events. `current_session_runner` stays
        running: a bare `shutdown()` on it hangs for a connected client.
        """
        try:
            client.close()
            return
        except Exception:
            logger.exception(
                "Error closing SocketModeClient: tenant_id=%r slack_bot_id=%r",
                tenant_id,
                slack_bot_id,
            )

        for stop_worker in (
            client.current_app_monitor.shutdown,
            client.message_processor.shutdown,
            client.message_workers.shutdown,
        ):
            try:
                stop_worker()
            except Exception:
                logger.exception(
                    "Error stopping SocketModeClient worker: tenant_id=%r slack_bot_id=%r",
                    tenant_id,
                    slack_bot_id,
                )

    def _drop_bot(self, tenant_id: str, bot_id: int) -> None:
        """Forget a bot's tokens and close its socket client, if it has one."""
        self.slack_bot_tokens.pop((tenant_id, bot_id), None)
        client: TenantSocketModeClient | None = self.socket_clients.pop(
            (tenant_id, bot_id), None
        )
        if client is None:
            return

        self._discard_client(client, tenant_id, bot_id)
        logger.info(
            "Dropped SocketModeClient: tenant_id=%r slack_bot_id=%r",
            tenant_id,
            bot_id,
        )

    def _drop_stale_bots(self, tenant_id: str, live_bot_ids: set[int]) -> None:
        """
        Drop this tenant's bots that are not in `live_bot_ids`.

        A deleted bot's socket stays open and Slack still sends it events. They
        are acked before the bot row is read, so Slack never retries them.
        """
        tracked_pairs: set[tuple[str, int]] = (
            self.socket_clients.keys() | self.slack_bot_tokens.keys()
        )
        for t_id, bot_id in tracked_pairs:
            if t_id != tenant_id or bot_id in live_bot_ids:
                continue
            self._drop_bot(tenant_id, bot_id)

    def _remove_tenant(self, tenant_id: str) -> None:
        """Drop every bot of the tenant and stop tracking it. Callers release its lock."""
        self._drop_stale_bots(tenant_id=tenant_id, live_bot_ids=set())
        self.tenant_ids.discard(tenant_id)

    @staticmethod
    def send_heartbeats(pod_id: str, tenant_ids: set[str]) -> None:
        current_time = int(time.time())
        logger.debug("Sending heartbeats for %s active tenants", len(tenant_ids))
        for tenant_id in tenant_ids:
            heartbeat_key = f"{OnyxRedisLocks.SLACK_BOT_HEARTBEAT_PREFIX}:{pod_id}"
            get_cache_backend(tenant_id=tenant_id).set(
                heartbeat_key, current_time, ex=TENANT_HEARTBEAT_EXPIRATION
            )

    @staticmethod
    def start_socket_client(
        slack_bot_id: int, tenant_id: str, slack_bot_tokens: SlackBotTokens
    ) -> TenantSocketModeClient | None:
        """Returns the socket client if this succeeds"""
        socket_client: TenantSocketModeClient = _get_socket_client(
            slack_bot_tokens, tenant_id, slack_bot_id
        )

        try:
            bot_info = socket_client.web_client.auth_test()

            if bot_info["ok"]:
                bot_user_id = bot_info["user_id"]
                user_info = socket_client.web_client.users_info(user=bot_user_id)
                if user_info["ok"]:
                    bot_name = (
                        user_info["user"]["real_name"] or user_info["user"]["name"]
                    )
                    socket_client.bot_name = bot_name
        except SlackApiError as e:
            # Any auth failure means connect() will also fail — bail early
            # so slack_sdk's socket_mode client never logs its own error.
            if any(
                code in str(e)
                for code in (
                    "not_authed",
                    "invalid_auth",
                    "token_expired",
                    "token_revoked",
                    "account_inactive",
                )
            ):
                logger.warning(
                    "Slack auth failed, skipping bot: tenant_id=%r slack_bot_id=%r error=%s",
                    tenant_id,
                    slack_bot_id,
                    e,
                )
                SlackbotHandler._discard_client(socket_client, tenant_id, slack_bot_id)
                return None

            logger.error(
                "Slack API error fetching bot info: %s for tenant: %s, app: %s",
                e,
                tenant_id,
                slack_bot_id,
            )
        except Exception as e:
            logger.error(
                "Error fetching bot info: %s for tenant: %s, app: %s",
                e,
                tenant_id,
                slack_bot_id,
            )

        process_slack_event = create_process_slack_event()
        socket_client.socket_mode_request_listeners.append(
            process_slack_event  # ty: ignore[invalid-argument-type]
        )

        # Establish a WebSocket connection to the Socket Mode servers.
        # connect() internally calls apps.connections.open; on auth failure
        # slack_sdk's socket_mode client logs its own error (shipped to
        # Sentry as ONYX-BACKEND-4) and re-raises. The common case is
        # caught above by the auth_test guard — this wrapper covers the
        # rarer path where bot_token is valid but app_token is not.
        try:
            socket_client.connect()
        except SlackApiError as e:
            logger.warning(
                "Failed to open Slack socket connection: tenant_id=%r slack_bot_id=%r error=%s",
                tenant_id,
                slack_bot_id,
                e,
            )
            SlackbotHandler._discard_client(socket_client, tenant_id, slack_bot_id)
            return None
        except Exception:
            # Returned, not raised, so one bot's failure does not end the pass.
            logger.exception(
                "Unexpected error opening Slack socket connection: tenant_id=%r slack_bot_id=%r",
                tenant_id,
                slack_bot_id,
            )
            SlackbotHandler._discard_client(socket_client, tenant_id, slack_bot_id)
            return None

        return socket_client

    @staticmethod
    def stop_socket_clients(
        pod_id: str, socket_clients: Dict[tuple[str, int], TenantSocketModeClient]
    ) -> None:
        socket_client_list = list(socket_clients.items())
        length = len(socket_client_list)

        x = 0
        for (tenant_id, slack_bot_id), client in socket_client_list:
            x += 1
            SlackbotHandler._discard_client(client, tenant_id, slack_bot_id)
            logger.info(
                "Stopped SocketModeClient %s/%s: pod_id=%r tenant_id=%r slack_bot_id=%r",
                x,
                length,
                pod_id,
                tenant_id,
                slack_bot_id,
            )

    def shutdown(
        self,
        signum: int | None,  # noqa: ARG002
        frame: FrameType | None,  # noqa: ARG002
    ) -> None:
        if not self.running:
            return

        logger.info("Shutting down gracefully")
        self.running = False
        self._shutdown_event.set()  # set the shutdown event

        self.acquire_thread.join(timeout=60.0)
        self.heartbeat_thread.join(timeout=60.0)

        logger.info("Stopping %s socket clients", len(self.socket_clients))
        SlackbotHandler.stop_socket_clients(self.pod_id, self.socket_clients)

        logger.info("Releasing locks for %s tenants", len(self.tenant_ids))
        for tenant_id in list(self.tenant_ids):
            if tenant_id in self.redis_locks:
                try:
                    self.redis_locks[tenant_id].release()
                    logger.info("Released lock for tenant %s", tenant_id)
                except CacheLockLostError:
                    pass
                except Exception as e:
                    logger.warning(
                        "Error releasing lock for tenant %s: %s", tenant_id, e
                    )
                finally:
                    del self.redis_locks[tenant_id]

        # Wait for background threads to finish (with a timeout)
        logger.info("Waiting for background threads to finish...")
        self.acquire_thread.join(timeout=5)
        self.heartbeat_thread.join(timeout=5)

        logger.info("Shutdown complete")
        sys.exit(0)


def sanitize_slack_payload(payload: dict) -> dict:
    """Remove message content from Slack payload for logging"""
    sanitized = {
        k: v for k, v in payload.items() if k not in _EXCLUDED_SLACK_PAYLOAD_FIELDS
    }
    # "message" is the selected message of a message shortcut.
    for nested in ("event", "message"):
        if isinstance(sanitized.get(nested), dict):
            sanitized[nested] = {
                k: v
                for k, v in sanitized[nested].items()
                if k not in _EXCLUDED_SLACK_PAYLOAD_FIELDS
            }
    return sanitized


def _channel_config(
    client: TenantSocketModeClient, channel_name: str | None
) -> SlackChannelConfig:
    with get_session_with_current_tenant() as db_session:
        return get_slack_channel_config_for_bot_and_channel(
            db_session=db_session,
            slack_bot_id=client.slack_bot_id,
            channel_name=channel_name,
        )


def _recalled_channel_config(
    client: TenantSocketModeClient, channel_id: str
) -> SlackChannelConfig | None:
    """The config without a Slack call, or None when the name is not known. It may
    only drop a message that starts no turn in a thread: before an answer, read
    `_current_channel_config`."""
    name = recall_channel_name(client.slack_bot_id, channel_id)
    return _channel_config(client, name) if name else None


def _current_channel_config(
    client: TenantSocketModeClient, channel_id: str
) -> tuple[dict[str, Any], SlackChannelConfig]:
    channel = get_channel_from_id(client.web_client, channel_id)
    name = channel.get("name")
    remember_channel_name(client.slack_bot_id, channel_id, name)
    return channel, _channel_config(client, name)


def _is_untagged_bot_post(event: dict[str, Any], bot_user_id: str | None) -> bool:
    is_bot_post = bool(
        event.get("bot_profile") or event.get("subtype") == "bot_message"
    )
    text = event.get("text") or ""
    return is_bot_post and (not bot_user_id or bot_user_id not in text)


def _is_thread_follow_up(event: dict[str, Any]) -> bool:
    """An untagged reply in a thread. `prefilter_requests` keeps it only where the
    bot already answers, so an old channel name must never drop it."""
    thread_ts = event.get("thread_ts")
    return (
        event.get("type") == "message"
        and event.get("channel_type") != "im"
        and thread_ts is not None
        and thread_ts != event.get("ts")
    )


def prefilter_requests(req: SocketModeRequest, client: TenantSocketModeClient) -> bool:
    """True to keep going, False to ignore this Slack request"""

    tenant_id = get_current_tenant_id()

    with get_session_with_current_tenant() as db_session:
        slack_bot: SlackBot | None = fetch_slack_bot_or_none(
            db_session=db_session, slack_bot_id=client.slack_bot_id
        )
        if slack_bot is None:
            # A deleted bot's socket stays open until the next acquisition cycle
            # closes it, so it can still deliver events.
            logger.warning(
                "Slack bot with ID '%s' not found. Skipping request.",
                client.slack_bot_id,
            )
            return False

        if not slack_bot.enabled:
            logger.info(
                "Slack bot with ID '%s' is disabled. Skipping request.",
                client.slack_bot_id,
            )
            return False

    # Resolved after the row checks, since a cache miss calls Slack.
    bot_token_user_id, bot_token_bot_id = get_onyx_bot_auth_ids(
        tenant_id, client.slack_bot_id, client.web_client
    )
    logger.info(
        "prefilter_requests: bot_token_user_id=%r bot_token_bot_id=%r",
        bot_token_user_id,
        bot_token_bot_id,
    )

    if req.type == "events_api":
        event = cast(dict[str, Any], req.payload.get("event", {}))
        msg = cast(str, event.get("text") or "")
        channel = cast(str | None, event.get("channel"))
        channel_specific_logger = setup_logger(extra={SLACK_CHANNEL_ID: channel})

        # This should never happen, but we can't continue without a channel since
        # we can't send a response without it
        if not channel:
            channel_specific_logger.warning("Found message without channel - skipping")
            return False

        if not msg and not (SLACKBOT_V2_ENABLED and event.get("files")):
            channel_specific_logger.warning(
                "Cannot respond to empty message - skipping"
            )
            return False

        if (
            req.payload.setdefault("event", {}).get("user", "")
            == _OFFICIAL_SLACKBOT_USER_ID
        ):
            channel_specific_logger.info(
                "Ignoring messages from Slack's official Slackbot"
            )
            return False

        if (
            msg in _SLACK_GREETINGS_TO_IGNORE
            or remove_onyx_bot_tag(
                tenant_id, client.slack_bot_id, msg, client=client.web_client
            )
            in _SLACK_GREETINGS_TO_IGNORE
        ):
            channel_specific_logger.error(
                "Ignoring weird Slack greeting message: '%s'", msg
            )
            channel_specific_logger.error(
                "Weird Slack greeting message payload: '%s'", req.payload
            )
            return False

        # Ensure that the message is a new message of expected type
        event_type = event.get("type")
        event.get("channel_type")

        if event_type not in ["app_mention", "message"]:
            return False

        bot_token_user_id, bot_token_bot_id = get_onyx_bot_auth_ids(
            tenant_id, client.slack_bot_id, client.web_client
        )
        if event_type == "message":
            is_onyx_bot_msg = False
            is_tagged = False

            event_user = event.get("user", "")
            event_bot_id = event.get("bot_id", "")

            is_dm = event.get("channel_type") == "im"
            if bot_token_user_id and f"<@{bot_token_user_id}>" in msg:
                is_tagged = True

            if bot_token_user_id and bot_token_user_id in event_user:
                is_onyx_bot_msg = True

            if bot_token_bot_id and bot_token_bot_id in event_bot_id:
                is_onyx_bot_msg = True

            # OnyxBot should never respond to itself
            if is_onyx_bot_msg:
                logger.info("Ignoring message from OnyxBot (self-message)")
                return False

            # DMs with the bot don't pick up the @OnyxBot so we have to keep the
            # caught events_api
            if is_tagged and not is_dm:
                # Let the tag flow handle this case, don't reply twice
                return False

        # Ignore things like channel_join, channel_leave, etc.
        # NOTE: "file_share" is just a message with a file attachment, so we
        # should not ignore it
        message_subtype = event.get("subtype")
        if message_subtype not in [None, "file_share", "bot_message"]:
            channel_specific_logger.info(
                "Ignoring message with subtype '%s' since it is a special message type",
                message_subtype,
            )
            return False

        message_ts = event.get("ts")
        thread_ts = event.get("thread_ts")
        if (
            thread_ts
            and message_ts != thread_ts
            and event_type != "app_mention"
            and event.get("channel_type") != "im"
        ):
            if not SLACKBOT_V2_ENABLED or not bot_is_in_thread(
                client.slack_bot_id, event["channel"], thread_ts
            ):
                channel_specific_logger.debug(
                    "Skipping message since it is not the root of a thread"
                )
                return False

        msg = cast(str, event.get("text", ""))
        if not msg and not (SLACKBOT_V2_ENABLED and event.get("files")):
            channel_specific_logger.error("Unable to process empty message")
            return False

        if _is_untagged_bot_post(event, bot_token_user_id):
            # `process_message` checks an old name again before an answer.
            config = (
                None
                if _is_thread_follow_up(event)
                else _recalled_channel_config(client, channel)
            )
            if config is None:
                _, config = _current_channel_config(client, channel)
            if not config.channel_config.get("respond_to_bots"):
                channel_specific_logger.info(
                    "Ignoring message from bot since respond_to_bots is disabled"
                )
                return False

    if req.type == "slash_commands":
        channel = req.payload.get("channel_id")
        channel_specific_logger = setup_logger(extra={SLACK_CHANNEL_ID: channel})

        if not channel:
            channel_specific_logger.error(
                "Received OnyxBot command without channel - skipping"
            )
            return False

        sender = req.payload.get("user_id")
        if not sender:
            channel_specific_logger.error(
                "Cannot respond to OnyxBot command without sender to respond to."
            )
            return False

    if not check_message_limit():
        return False

    # Don't log Slack message content
    logger.debug(
        "Handling Slack request: client.bot_name=%r 'sanitize_slack_payload(req.payload)=%r'",
        client.bot_name,
        sanitize_slack_payload(req.payload),
    )
    return True


def process_feedback(req: SocketModeRequest, client: TenantSocketModeClient) -> None:
    if actions := req.payload.get("actions"):
        action = cast(dict[str, Any], actions[0])
        feedback_type = cast(str, action.get("action_id"))
        feedback_msg_reminder = cast(str, action.get("value"))
        feedback_id = cast(str, action.get("block_id"))
        channel_id = cast(str, req.payload["container"]["channel_id"])
        thread_ts = cast(
            str,
            req.payload["container"].get("thread_ts")
            or req.payload["container"].get("message_ts"),
        )
    else:
        logger.error("Unable to process feedback. Action not found")
        return

    user_id = cast(str, req.payload["user"]["id"])

    handle_slack_feedback(
        feedback_id=feedback_id,
        feedback_type=feedback_type,
        feedback_msg_reminder=feedback_msg_reminder,
        client=client.web_client,
        user_id_to_post_confirmation=user_id,
        channel_id_to_post_confirmation=channel_id,
        thread_ts_to_post_confirmation=thread_ts,
    )

    query_event_id, _, _ = decompose_action_id(feedback_id)
    logger.info("Successfully handled QA feedback for event: %s", query_event_id)


def build_request_details(
    req: SocketModeRequest,
    client: TenantSocketModeClient,
    channel_info: dict[str, Any],
) -> SlackMessageInfo:
    tagged: bool = False

    tenant_id = get_current_tenant_id()
    if req.type == "events_api":
        event = cast(dict[str, Any], req.payload["event"])
        msg = cast(str, event.get("text", ""))
        channel = cast(str, event["channel"])

        bot_token_user_id, _ = get_onyx_bot_auth_ids(
            tenant_id, client.slack_bot_id, client.web_client
        )
        message_ts = event.get("ts")
        thread_ts = event.get("thread_ts")
        sender_id = event.get("user") or None
        expert_info = expert_info_from_slack_id(
            sender_id, bot_user_info_fetcher(client.web_client), user_cache={}
        )
        email = expert_info.email if expert_info else None

        msg = remove_onyx_bot_tag(
            tenant_id, client.slack_bot_id, msg, client=client.web_client
        )

        logger.info("Received Slack message: %s", msg)

        event_type = event.get("type")
        if event_type == "app_mention":
            tagged = True

        if event_type == "message":
            if bot_token_user_id:
                if f"<@{bot_token_user_id}>" in msg:
                    tagged = True

        if tagged:
            logger.debug("User tagged OnyxBot")

        # Build Slack context for federated search
        # Get proper channel type from Slack API instead of relying on event.channel_type
        channel_type = get_channel_type(channel_info)

        slack_context = SlackContext(
            channel_type=channel_type,
            channel_id=channel,
            user_id=sender_id or "unknown",
            message_ts=message_ts,
        )
        logger.info(
            "build_request_details: Capturing Slack context: channel_type=%s channel_id=%s message_ts=%s",
            channel_type,
            channel,
            message_ts,
        )

        if thread_ts != message_ts and thread_ts is not None:
            thread_messages: list[ThreadMessage] = read_slack_thread(
                tenant_id=tenant_id,
                slack_bot_id=client.slack_bot_id,
                channel=channel,
                thread=thread_ts,
                client=client.web_client,
                until_ts=message_ts,
            )
        else:
            sender_display_name = None
            if expert_info:
                sender_display_name = expert_info.display_name
                if sender_display_name is None:
                    sender_display_name = (
                        f"{expert_info.first_name} {expert_info.last_name}"
                        if expert_info.last_name
                        else expert_info.first_name
                    )
                if sender_display_name is None:
                    sender_display_name = expert_info.email
            thread_messages = [
                ThreadMessage(
                    message=msg, sender=sender_display_name, role=MessageType.USER
                )
            ]

        return SlackMessageInfo(
            thread_messages=thread_messages,
            channel_to_respond=channel,
            channel_name=channel_info.get("name"),
            msg_to_respond=cast(str, message_ts or thread_ts),
            thread_to_respond=cast(str, thread_ts or message_ts),
            sender_id=sender_id,
            email=email,
            bypass_filters=tagged,
            is_slash_command=False,
            is_bot_dm=event.get("channel_type") == "im",
            is_thread_follow_up=(
                not tagged
                and thread_ts is not None
                and thread_ts != message_ts
                and event.get("channel_type") != "im"
            ),
            slack_context=slack_context,  # Add Slack context for federated search
            files=_message_files(event),
        )

    elif req.type == "slash_commands":
        channel = req.payload["channel_id"]
        channel_name = req.payload["channel_name"]
        msg = req.payload["text"]
        sender = req.payload["user_id"]
        expert_info = expert_info_from_slack_id(
            sender, bot_user_info_fetcher(client.web_client), user_cache={}
        )
        email = expert_info.email if expert_info else None

        channel_type = get_channel_type(channel_info)

        slack_context = SlackContext(
            channel_type=channel_type,
            channel_id=channel,
            user_id=sender,
            message_ts=None,  # Slash commands don't have a message timestamp
        )
        logger.info(
            "build_request_details: Capturing Slack context for slash command: channel_type=%s channel_id=%s",
            channel_type,
            channel,
        )

        single_msg = ThreadMessage(message=msg, sender=None, role=MessageType.USER)

        return SlackMessageInfo(
            thread_messages=[single_msg],
            channel_to_respond=channel,
            channel_name=channel_info.get("name"),
            msg_to_respond=None,
            thread_to_respond=None,
            sender_id=sender,
            email=email,
            bypass_filters=True,
            is_slash_command=True,
            is_bot_dm=channel_name == "directmessage",
            slack_context=slack_context,  # Add Slack context for federated search
        )

    elif req.type == "interactive":
        message = cast(dict[str, Any], req.payload["message"])
        channel = cast(str, req.payload["channel"]["id"])
        sender = cast(str, req.payload["user"]["id"])
        message_ts = cast(str, message["ts"])
        expert_info = expert_info_from_slack_id(
            sender, bot_user_info_fetcher(client.web_client), user_cache={}
        )
        selected = ThreadMessage(
            message=remove_onyx_bot_tag(
                tenant_id,
                client.slack_bot_id,
                message.get("text", ""),
                client=client.web_client,
            ),
            sender=fetch_user_semantic_id_from_id(
                message.get("user"), client.web_client
            ),
            role=MessageType.USER,
        )
        # A reply in a thread comes with the thread before it.
        thread_ts = message.get("thread_ts")
        earlier = (
            read_slack_thread(
                tenant_id=tenant_id,
                slack_bot_id=client.slack_bot_id,
                channel=channel,
                thread=thread_ts,
                client=client.web_client,
                until_ts=message_ts,
            )
            if thread_ts and thread_ts != message_ts
            else []
        )
        # The selected reply is `selected`; it is missing from the thread read
        # when it has no text, so it is left out by its timestamp.
        earlier = [m for m in earlier if m.ts != message_ts]
        return SlackMessageInfo(
            thread_messages=[*earlier, selected],
            channel_to_respond=channel,
            channel_name=channel_info.get("name"),
            msg_to_respond=message_ts,
            thread_to_respond=thread_ts or message_ts,
            sender_id=sender,
            email=expert_info.email if expert_info else None,
            bypass_filters=True,
            is_slash_command=False,
            is_bot_dm=req.payload["channel"]["name"] == "directmessage",
            slack_context=SlackContext(
                channel_type=get_channel_type(channel_info),
                channel_id=channel,
                user_id=sender,
                message_ts=message_ts,
            ),
            files=_message_files(message),
        )

    raise RuntimeError("Programming fault, this should never happen.")


def _message_files(message: dict[str, Any]) -> list[SlackFile]:
    return [SlackFile.model_validate(file) for file in message.get("files", [])]


def apologize_for_fail(
    details: SlackMessageInfo,
    client: TenantSocketModeClient,
) -> None:
    respond_in_thread_or_channel(
        client=client.web_client,
        channel=details.channel_to_respond,
        thread_ts=details.msg_to_respond,
        text="Sorry, we weren't able to find anything relevant :cold_sweat:",
    )


def process_message(
    req: SocketModeRequest,
    client: TenantSocketModeClient,
    notify_no_answer: bool = NOTIFY_SLACKBOT_NO_ANSWER,
) -> None:
    tenant_id = get_current_tenant_id()
    if req.type == "events_api":
        event = cast(dict[str, Any], req.payload["event"])
        event_type = event.get("type")
        logger.info(
            "process_message start: tenant_id=%r req.type=%r req.envelope_id=%r event_type=%r",
            tenant_id,
            req.type,
            req.envelope_id,
            event_type,
        )
    else:
        logger.info(
            "process_message start: tenant_id=%r req.type=%r req.envelope_id=%r",
            tenant_id,
            req.type,
            req.envelope_id,
        )

    # Throw out requests that can't or shouldn't be handled
    if not prefilter_requests(req, client):
        logger.info(
            "process_message prefiltered: tenant_id=%r req.type=%r req.envelope_id=%r",
            tenant_id,
            req.type,
            req.envelope_id,
        )
        return

    channel = cast(str, _extract_channel_from_request(req))
    event = req.payload.get("event", {})
    is_follow_up = _is_thread_follow_up(event)
    is_tagged = req.type != "events_api" or event.get("type") == "app_mention"
    is_ignored = partial(
        is_ignored_by_channel_config,
        bypass_filters=is_tagged,
        is_bot_dm=event.get("channel_type") == "im",
        is_thread_follow_up=is_follow_up,
    )
    is_untagged_bot_post = False
    if event:
        bot_user_id, _ = get_onyx_bot_auth_ids(
            tenant_id, client.slack_bot_id, client.web_client
        )
        is_untagged_bot_post = _is_untagged_bot_post(event, bot_user_id)

    # Most channel messages are not for the bot. Slack allows about 50
    # `conversations.info` calls per minute, so drop them without a call.
    if event.get("type") == "message" and not is_follow_up:
        recalled = _recalled_channel_config(client, channel)
        if recalled and is_ignored(recalled.channel_config):
            return

    channel_info, slack_channel_config = _current_channel_config(client, channel)
    if is_ignored(slack_channel_config.channel_config):
        return
    if is_untagged_bot_post and not slack_channel_config.channel_config.get(
        "respond_to_bots"
    ):
        return

    details = build_request_details(req, client, channel_info)

    follow_up = bool(
        slack_channel_config.channel_config
        and slack_channel_config.channel_config.get("follow_up_tags") is not None
    )

    feedback_reminder_id = (
        None
        if SLACKBOT_V2_ENABLED
        else schedule_feedback_reminder(
            details=details, client=client.web_client, include_followup=follow_up
        )
    )

    failed = handle_message(
        message_info=details,
        slack_channel_config=slack_channel_config,
        client=client.web_client,
        feedback_reminder_id=feedback_reminder_id,
    )

    if failed:
        if feedback_reminder_id:
            remove_scheduled_feedback_reminder(
                client=client.web_client,
                channel=details.sender_id,
                msg_id=feedback_reminder_id,
            )
        if notify_no_answer:
            apologize_for_fail(details, client)

    logger.info(
        "process_message finished: success=%s tenant_id=%r req.type=%r req.envelope_id=%r",
        not failed,
        tenant_id,
        req.type,
        req.envelope_id,
    )


def handle_ask_onyx_shortcut(
    req: SocketModeRequest, client: TenantSocketModeClient
) -> None:
    """Slack shows the shortcut in every conversation, but the bot can read and
    post only in those that it is in. The response URL works in all of them."""
    try:
        channel = get_channel_from_id(client.web_client, req.payload["channel"]["id"])
        # A DM has no `is_member`.
        is_member = channel.get("is_member", True)
    except SlackApiError as e:
        if e.response.get("error") != "channel_not_found":
            raise
        is_member = False
    if is_member:
        return process_message(req, client)
    WebhookClient(req.payload["response_url"]).send(
        text=NOT_IN_CONVERSATION_TEXT, response_type="ephemeral"
    )


def acknowledge_message(req: SocketModeRequest, client: TenantSocketModeClient) -> None:
    response = SocketModeResponse(envelope_id=req.envelope_id)
    client.send_socket_mode_response(response)


def action_routing(req: SocketModeRequest, client: TenantSocketModeClient) -> None:
    if actions := req.payload.get("actions"):
        action = cast(dict[str, Any], actions[0])

        if action["action_id"] in [DISLIKE_BLOCK_ACTION_ID, LIKE_BLOCK_ACTION_ID]:
            return process_feedback(req, client)
        elif action["action_id"] in [
            SHOW_EVERYONE_ACTION_ID,
            KEEP_TO_YOURSELF_ACTION_ID,
        ]:
            # Publish ephemeral message or keep hidden in main channel
            return handle_publish_ephemeral_message_button(
                req, client, action["action_id"]
            )
        elif action["action_id"] == FEEDBACK_DOC_BUTTON_BLOCK_ACTION_ID:
            return handle_doc_feedback_button(req, client)
        elif action["action_id"] == FOLLOWUP_BUTTON_ACTION_ID:
            return handle_followup_button(req, client)
        elif action["action_id"] == IMMEDIATE_RESOLVED_BUTTON_ACTION_ID:
            return handle_followup_resolved_button(req, client, immediate=True)
        elif action["action_id"] == FOLLOWUP_BUTTON_RESOLVED_ACTION_ID:
            return handle_followup_resolved_button(req, client, immediate=False)
        elif action["action_id"] == GENERATE_ANSWER_BUTTON_ACTION_ID:
            return handle_generate_answer_button(req, client)
        elif action["action_id"] in TOOL_APPROVAL_ACTION_CHOICES:
            return handle_tool_approval_button(req, client, action["action_id"])
        elif action["action_id"].startswith(f"{TOOL_QUESTION_OPTION_ACTION_ID}:"):
            return handle_tool_question_button(req, client)


def view_routing(req: SocketModeRequest, client: TenantSocketModeClient) -> None:
    if view := req.payload.get("view"):
        if view["callback_id"] == VIEW_DOC_FEEDBACK_ID:
            return process_feedback(req, client)


def _extract_channel_from_request(req: SocketModeRequest) -> str | None:
    """Best-effort channel extraction from any Slack request type."""
    if req.type == "events_api":
        return cast(dict[str, Any], req.payload.get("event", {})).get("channel")
    elif req.type == "slash_commands":
        return req.payload.get("channel_id")
    elif req.type == "interactive":
        container = req.payload.get("container", {})
        return container.get("channel_id") or req.payload.get("channel", {}).get("id")
    return None


_GATED_NOTICE = (
    "Your organization's subscription has expired. Please contact your Onyx "
    "administrator to restore access."
)
_READ_ONLY_NOTICE = (
    "Your organization's Onyx playground trial has ended, so the bot is paused. "
    "Please contact your Onyx administrator."
)


def _check_tenant_gated(client: TenantSocketModeClient, req: SocketModeRequest) -> bool:
    """Check if the current tenant is gated (suspended or license expired), or
    a playground tenant in the read-only week after its trial.

    Multi-tenant: checks the gated and read-only tenant Redis sets (populated
    by the control plane). Self-hosted: checks the cached license metadata for
    expiry.

    Returns True if blocked.
    """
    from onyx.server.settings.models import ApplicationStatus

    is_gated: bool = fetch_ee_implementation_or_noop(
        "onyx.server.tenants.product_gating",
        "is_tenant_gated",
        False,
    )(get_current_tenant_id())

    # Self-hosted path: check license metadata cache
    if not is_gated:
        get_cached_metadata = fetch_ee_implementation_or_noop(
            "onyx.db.license",
            "get_cached_license_metadata",
            None,
        )
        metadata = get_cached_metadata()
        if metadata is not None:
            if metadata.status == ApplicationStatus.GATED_ACCESS:
                is_gated = True

    notice: str | None = _GATED_NOTICE if is_gated else None
    if (
        notice is None
        and IS_PLAYGROUND
        and fetch_ee_implementation_or_noop(
            "onyx.server.tenants.product_gating",
            "is_tenant_read_only",
            False,
        )(get_current_tenant_id())
    ):
        notice = _READ_ONLY_NOTICE

    if notice is None:
        return False

    # Only notify once per user action:
    # - Skip bot messages (avoids feedback loop from our own response)
    # - Skip app_mention events (Slack fires both app_mention AND message
    #   for @mentions; we respond on the message event only)
    event = req.payload.get("event", {}) if req.type == "events_api" else {}
    is_bot_event = bool(
        event.get("bot_id")
        or event.get("bot_profile")
        or event.get("subtype") == "bot_message"
    )
    is_duplicate_mention = event.get("type") == "app_mention"
    # A read-only workspace's bot answers only a request meant for it: a slash
    # command, a mention or a direct message, not every message in its
    # channels.
    addressed = (
        req.type == "slash_commands"
        or event.get("type") == "app_mention"
        or event.get("channel_type") == "im"
    )
    should_notify = (
        not is_bot_event and addressed and _slack_bot_enabled(client)
        if notice == _READ_ONLY_NOTICE
        else not is_bot_event and not is_duplicate_mention
    )
    if should_notify:
        channel = _extract_channel_from_request(req)
        thread_ts = event.get("thread_ts") or event.get("ts")
        # A slash command is answered privately, as the bot answers it.
        command_user = (
            req.payload.get("user_id") if req.type == "slash_commands" else None
        )
        if channel:
            respond_in_thread_or_channel(
                client=client.web_client,
                channel=channel,
                thread_ts=thread_ts,
                text=notice,
                receiver_ids=[command_user] if command_user else None,
            )
    logger.info(
        "Blocked Slack request for %s tenant %s",
        "gated" if notice == _GATED_NOTICE else "read-only",
        get_current_tenant_id(),
    )
    return True


def _slack_bot_enabled(client: TenantSocketModeClient) -> bool:
    """Whether the bot behind this socket still exists and is enabled. A
    disabled bot's socket can still deliver events, and the bot stays silent."""
    with get_session_with_current_tenant() as db_session:
        slack_bot = fetch_slack_bot_or_none(
            db_session=db_session, slack_bot_id=client.slack_bot_id
        )
    return slack_bot is not None and slack_bot.enabled


NOT_IN_CONVERSATION_TEXT = (
    "Onyx is not in this conversation, so it cannot answer here. Add the bot to "
    "the channel and try again, or send it a direct message."
)
_ASSISTANT_EVENT_HANDLERS = {
    "assistant_thread_started": handle_assistant_thread_started,
    "agent_session_stopped": handle_agent_session_stopped,
    "app_home_opened": handle_app_home_opened,
}


def create_process_slack_event() -> Callable[
    [TenantSocketModeClient, SocketModeRequest], None
]:
    def process_slack_event(
        client: TenantSocketModeClient, req: SocketModeRequest
    ) -> None:
        # Always respond right away, if Slack doesn't receive these frequently enough
        # it will assume the Bot is DEAD!!! :(
        acknowledge_message(req, client)

        if _check_tenant_gated(client, req):
            return

        try:
            if req.type == "interactive":
                if req.payload.get("type") == "block_actions":
                    return action_routing(req, client)
                elif req.payload.get("type") == "view_submission":
                    return view_routing(req, client)
                elif (
                    req.payload.get("type") == "message_action"
                    and req.payload.get("callback_id") == ASK_ONYX_SHORTCUT_CALLBACK_ID
                ):
                    return handle_ask_onyx_shortcut(req, client)
            elif req.type == "events_api" and (
                handler := _ASSISTANT_EVENT_HANDLERS.get(
                    req.payload.get("event", {}).get("type")
                )
            ):
                return handler(req, client)
            elif req.type == "events_api" or req.type == "slash_commands":
                return process_message(req, client)
        except Exception:
            logger.exception("Failed to process slack event")

    return process_slack_event


def _get_socket_client(
    slack_bot_tokens: SlackBotTokens, tenant_id: str, slack_bot_id: int
) -> TenantSocketModeClient:
    # For more info on how to set this up, checkout the docs:
    # https://docs.onyx.app/admins/getting_started/slack_bot_setup

    # use the retry handlers built into the slack sdk
    connection_error_retry_handler = ConnectionErrorRetryHandler()
    rate_limit_error_retry_handler = RateLimitErrorRetryHandler(max_retry_count=7)
    slack_retry_handlers: list[RetryHandler] = [
        connection_error_retry_handler,
        rate_limit_error_retry_handler,
    ]

    return TenantSocketModeClient(
        # This app-level token will be used only for establishing a connection
        app_token=slack_bot_tokens.app_token,
        web_client=WebClient(
            token=slack_bot_tokens.bot_token,
            base_url=SLACK_API_URL,
            retry_handlers=slack_retry_handlers,
        ),
        tenant_id=tenant_id,
        slack_bot_id=slack_bot_id,
    )


if __name__ == "__main__":
    SqlEngine.init_engine(pool_size=20, max_overflow=5)

    # Start telemetry before the handler starts message-processing threads.
    start_telemetry("slack")

    # Before the handler: it starts threads that take tenant locks, and a failed
    # check must not leave those locks held.
    set_is_ee_if_available()
    validate_encryption_configuration()

    logger.info("Starting SlackbotHandler")
    tenant_handler = SlackbotHandler()

    setup_tracing()

    try:
        # Keep the main thread alive
        while tenant_handler.running:
            time.sleep(1)

    except Exception:
        logger.exception("Fatal error in main thread")
        tenant_handler.shutdown(None, None)
