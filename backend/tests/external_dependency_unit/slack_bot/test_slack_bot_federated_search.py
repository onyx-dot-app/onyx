# NOTE: ruff and black disagree after applying this noqa, so we just set file-level.
# ruff: noqa: ARG005
import os
from collections.abc import Generator
from typing import Any
from unittest.mock import MagicMock, Mock, patch
from uuid import uuid4

from onyx.db.llm import update_default_model, upsert_llm_provider
from onyx.server.manage.llm.models import (
    LLMProviderUpsertRequest,
    ModelConfigurationUpsertRequest,
)

# Set environment variables to disable model server for testing
os.environ["DISABLE_MODEL_SERVER"] = "true"
os.environ["MODEL_SERVER_HOST"] = "disabled"
os.environ["MODEL_SERVER_PORT"] = "9000"

import pytest
from slack_sdk.errors import SlackApiError
from sqlalchemy import inspect
from sqlalchemy.orm import Session

from onyx.configs.constants import FederatedConnectorSource
from onyx.context.search.federated.slack_search import fetch_and_cache_channel_metadata
from onyx.db.enums import LLMModelFlowType
from onyx.db.models import (
    DocumentSet,
    FederatedConnector,
    FederatedConnector__DocumentSet,
    LLMProvider,
    Persona,
    Persona__DocumentSet,
    Persona__Tool,
    SlackBot,
    SlackChannelConfig,
    User,
)
from onyx.db.tools import get_builtin_tool
from onyx.llm.constants import LlmProviderNames
from onyx.onyxbot.slack.listener import process_message
from onyx.onyxbot.slack.models import ChannelType
from onyx.tools.built_in_tools import SearchTool
from tests.external_dependency_unit.conftest import create_test_user
from tests.utils.secret_names import TestSecret


def _create_test_persona_with_slack_config(db_session: Session) -> Persona | None:
    """Helper to create a test persona configured for Slack federated search"""
    unique_id = str(uuid4())[:8]
    document_set = DocumentSet(
        name=f"test_slack_docs_{unique_id}",
        description="Test document set for Slack federated search",
    )
    db_session.add(document_set)
    db_session.flush()

    persona = Persona(
        name=f"test_slack_persona_{unique_id}",
        description="Test persona for Slack federated search",
        system_prompt="You are a helpful assistant.",
        task_prompt="Answer the user's question based on the provided context.",
    )
    db_session.add(persona)
    db_session.flush()

    persona_doc_set = Persona__DocumentSet(
        persona_id=persona.id,
        document_set_id=document_set.id,
    )
    db_session.add(persona_doc_set)
    db_session.commit()

    # Built-in tools are automatically seeded by migrations

    try:
        search_tool = get_builtin_tool(db_session=db_session, tool_type=SearchTool)
        if search_tool:
            persona_tool = Persona__Tool(persona_id=persona.id, tool_id=search_tool.id)
            db_session.add(persona_tool)
    except RuntimeError:
        # SearchTool not found, skip adding it
        pass

    db_session.commit()

    # Prompts are now directly on the persona table, no need for joinedload
    return persona


def _create_mock_slack_request(
    text: str, channel_id: str = "C1234567890", slack_bot_id: int = 12345
) -> Mock:
    """Create a mock Slack request"""
    mock_req = Mock()
    mock_req.type = "events_api"
    mock_req.envelope_id = "test_envelope_id"
    mock_req.payload = {
        "event": {
            "type": "app_mention",
            "text": f"<@U1234567890> {text}",
            "channel": channel_id,
            "user": "U9876543210",
            "ts": "1234567890.123456",
        }
    }
    mock_req.slack_bot_id = slack_bot_id
    return mock_req


def _create_mock_slack_client(
    channel_id: str = "C1234567890",  # noqa: ARG001
    slack_bot_id: int = 12345,
) -> Mock:
    """Create a mock Slack client"""
    mock_client = Mock()
    mock_client.slack_bot_id = slack_bot_id
    mock_client.web_client = Mock()

    mock_post_message_response = {"ok": True, "message_ts": "1234567890.123456"}
    mock_client.web_client.chat_postMessage = Mock(
        return_value=mock_post_message_response
    )

    mock_users_info_response = Mock()
    # A real SlackResponse carries the whole parsed body (including ``ok``) in
    # ``.data``, and its subscript access reads from it.
    mock_users_info_response.data = {
        "ok": True,
        "user": {
            "id": "U9876543210",
            "name": "testuser",
            "real_name": "Test User",
            "profile": {
                "display_name": "Test User",
                "first_name": "Test",
                "last_name": "User",
                "email": "test@example.com",
            },
        },
    }
    mock_users_info_response.__getitem__ = Mock(
        side_effect=mock_users_info_response.data.__getitem__
    )
    mock_client.web_client.users_info = Mock(return_value=mock_users_info_response)

    mock_auth_test_response = {
        "ok": True,
        "user_id": "U1234567890",
        "bot_id": "B1234567890",
    }
    mock_client.web_client.auth_test = Mock(return_value=mock_auth_test_response)

    def mock_conversations_info_response(channel: str) -> Mock:
        channel_id = channel
        if channel_id == "C1234567890":  # general - public
            mock_response = Mock()
            mock_response.validate.return_value = None
            mock_response.data = {
                "channel": {
                    "id": "C1234567890",
                    "name": "general",
                    "is_channel": True,
                    "is_private": False,
                    "is_group": False,
                    "is_mpim": False,
                    "is_im": False,
                }
            }
            mock_response.__getitem__ = lambda self, key: mock_response.data[key]
            return mock_response
        elif channel_id == "C1111111111":  # support - public
            mock_response = Mock()
            mock_response.validate.return_value = None
            mock_response.data = {
                "channel": {
                    "id": "C1111111111",
                    "name": "support",
                    "is_channel": True,
                    "is_private": False,
                    "is_group": False,
                    "is_mpim": False,
                    "is_im": False,
                }
            }
            mock_response.__getitem__ = lambda self, key: mock_response.data[key]
            return mock_response
        elif channel_id == "C9999999999":  # dev-team - private
            mock_response = Mock()
            mock_response.validate.return_value = None
            mock_response.data = {
                "channel": {
                    "id": "C9999999999",
                    "name": "dev-team",
                    "is_channel": True,
                    "is_private": True,
                    "is_group": False,
                    "is_mpim": False,
                    "is_im": False,
                }
            }
            mock_response.__getitem__ = lambda self, key: mock_response.data[key]
            return mock_response
        elif channel_id == "D1234567890":  # DM
            mock_response = Mock()
            mock_response.validate.return_value = None
            mock_response.data = {
                "channel": {
                    "id": "D1234567890",
                    "name": "directmessage",
                    "is_channel": False,
                    "is_private": False,
                    "is_group": False,
                    "is_mpim": False,
                    "is_im": True,
                }
            }
            mock_response.__getitem__ = lambda self, key: mock_response.data[key]
            return mock_response
        else:
            mock_response = Mock()
            mock_response.validate.side_effect = Exception("channel_not_found")
            return mock_response

    mock_client.web_client.conversations_info = Mock(
        side_effect=mock_conversations_info_response
    )

    mock_client.web_client.conversations_members = Mock(
        return_value={"ok": True, "members": ["U9876543210", "U1234567890"]}
    )

    mock_client.web_client.conversations_replies = Mock(
        return_value={"ok": True, "messages": []}
    )

    return mock_client


@pytest.fixture(autouse=True)
def _no_token_budgets() -> Generator[None, None, None]:
    """Budgets left in the shared DB by other suites must not block these
    answers; enforcement is covered in test_llm_entrypoint_budgets.py."""
    with patch(
        "onyx.onyxbot.slack.handlers.handle_regular_answer.check_token_rate_limits"
    ):
        yield


@pytest.mark.secrets(TestSecret.OPENAI_API_KEY)
class TestSlackBotFederatedSearch:
    """Test Slack bot federated search functionality"""

    def _setup_test_environment(
        self, db_session: Session
    ) -> tuple[User, Persona, FederatedConnector, SlackBot, SlackChannelConfig]:
        """Setup test environment with user, persona, and federated connector"""
        user = create_test_user(db_session, "slack_bot_test")

        persona = _create_test_persona_with_slack_config(db_session)
        if persona is None:
            raise ValueError("Failed to create test persona")

        federated_connector = FederatedConnector(
            source=FederatedConnectorSource.FEDERATED_SLACK,
            credentials={"workspace_url": "https://test.slack.com"},
        )
        db_session.add(federated_connector)
        db_session.flush()
        # Expire to ensure credentials is reloaded as SensitiveValue from DB
        db_session.expire(federated_connector)

        # Associate the federated connector with the persona's document sets
        # This is required for Slack federated search to be enabled
        for doc_set in persona.document_sets:
            federated_doc_set_mapping = FederatedConnector__DocumentSet(
                federated_connector_id=federated_connector.id,
                document_set_id=doc_set.id,
                entities={},  # Empty entities for test
            )
            db_session.add(federated_doc_set_mapping)
        db_session.flush()

        unique_id = str(uuid4())[:8]
        slack_bot = SlackBot(
            name=f"Test Slack Bot {unique_id}",
            bot_token=f"xoxb-test-token-{unique_id}",
            app_token=f"xapp-test-token-{unique_id}",
            user_token=f"xoxp-test-user-token-{unique_id}",
            enabled=True,
        )
        db_session.add(slack_bot)
        db_session.flush()
        # Expire to ensure tokens are reloaded as SensitiveValue from DB
        db_session.expire(slack_bot)

        slack_channel_config = SlackChannelConfig(
            slack_bot_id=slack_bot.id,
            persona_id=persona.id,
            channel_config={"channel_name": "general", "disabled": False},
            enable_auto_filters=True,
            is_default=True,
        )
        db_session.add(slack_channel_config)
        db_session.commit()

        return user, persona, federated_connector, slack_bot, slack_channel_config

    def _setup_slack_mocks(self, channel_name: str) -> tuple[list, list]:
        """Setup only Slack API mocks - everything else runs live"""
        patches = [
            patch("slack_sdk.WebClient.search_messages"),
            patch("onyx.context.search.federated.slack_search.query_slack"),
            patch("onyx.onyxbot.slack.listener.get_channel_type_from_id"),
            patch("onyx.context.search.utils.get_query_embeddings"),
        ]

        started_patches = [p.start() for p in patches]

        self._setup_slack_api_mocks(started_patches[0], started_patches[0])

        self._setup_query_slack_mock(started_patches[1], channel_name)

        self._setup_channel_type_mock(started_patches[2], channel_name)

        self._setup_embedding_mock(started_patches[3])

        return patches, started_patches

    def _setup_embedding_mock(self, mock_get_query_embeddings: Mock) -> None:
        """Mock embedding calls to avoid model server dependency"""
        # Return a dummy embedding vector for any query
        mock_get_query_embeddings.return_value = [[0.1] * 768]  # 768-dimensional vector

    def _setup_slack_api_mocks(
        self,
        mock_search_messages: Mock,
        mock_conversations_info: Mock,  # noqa: ARG002
    ) -> None:
        """Setup Slack API mocks to return controlled data for testing filtering"""
        mock_search_response = Mock()
        mock_search_response.validate.return_value = None
        mock_search_response.get.return_value = {
            "matches": [
                {
                    "text": "Performance issue in API",
                    "permalink": "https://test.slack.com/archives/C1234567890/p1234567890",
                    "ts": "1234567890.123456",
                    "channel": {"id": "C1234567890", "name": "general"},
                    "username": "user1",
                    "score": 0.9,
                },
                {
                    "text": "Performance issue in dashboard",
                    "permalink": "https://test.slack.com/archives/C1111111111/p1234567891",
                    "ts": "1234567891.123456",
                    "channel": {"id": "C1111111111", "name": "support"},
                    "username": "user2",
                    "score": 0.8,
                },
                {
                    "text": "Performance issue in private channel",
                    "permalink": "https://test.slack.com/archives/C9999999999/p1234567892",
                    "ts": "1234567892.123456",
                    "channel": {"id": "C9999999999", "name": "dev-team"},
                    "username": "user3",
                    "score": 0.7,
                },
                {
                    "text": "Performance issue in DM",
                    "permalink": "https://test.slack.com/archives/D1234567890/p1234567893",
                    "ts": "1234567893.123456",
                    "channel": {"id": "D1234567890", "name": "directmessage"},
                    "username": "user4",
                    "score": 0.6,
                },
            ]
        }
        mock_search_messages.return_value = mock_search_response

    def _setup_query_slack_mock(
        self, mock_query_slack: Mock, channel_name: str
    ) -> None:
        """Setup query_slack mock to capture filtering parameters"""
        from onyx.context.search.federated.slack_search import SlackQueryResult

        def mock_query_slack_capture_params(
            query_string: str,  # noqa: ARG001
            access_token: str,  # noqa: ARG001
            limit: int | None = None,  # noqa: ARG001
            allowed_private_channel: str | None = None,
            bot_token: str | None = None,  # noqa: ARG001
            include_dm: bool = False,
            entities: dict | None = None,  # noqa: ARG001
            available_channels: list | None = None,  # noqa: ARG001
            channel_metadata_dict: dict | None = None,  # noqa: ARG001
        ) -> SlackQueryResult:
            self._captured_filtering_params = {  # ty: ignore[unresolved-attribute]
                "allowed_private_channel": allowed_private_channel,
                "include_dm": include_dm,
                "channel_name": channel_name,
            }

            return SlackQueryResult(messages=[], filtered_channels=[])

        mock_query_slack.side_effect = mock_query_slack_capture_params

    def _setup_channel_type_mock(
        self,
        mock_get_channel_type_from_id: Mock,
        channel_name: str,  # noqa: ARG002
    ) -> None:
        """Setup get_channel_type_from_id mock to return correct channel types"""

        def mock_channel_type_response(
            web_client: Mock,  # noqa: ARG001
            channel_id: str,
        ) -> ChannelType:
            if channel_id == "C1234567890":  # general - public
                return ChannelType.PUBLIC_CHANNEL
            elif channel_id == "C1111111111":  # support - public
                return ChannelType.PUBLIC_CHANNEL
            elif channel_id == "C9999999999":  # dev-team - private
                return ChannelType.PRIVATE_CHANNEL
            elif channel_id == "D1234567890":  # DM
                return ChannelType.IM
            else:
                return ChannelType.PUBLIC_CHANNEL  # default

        mock_get_channel_type_from_id.side_effect = mock_channel_type_response

    def _setup_llm_provider(self, db_session: Session, api_key: str) -> None:
        """Create a default LLM provider in the database for testing with real API key"""
        # Delete any existing default LLM provider to ensure clean state
        # Use SQL-level delete to properly trigger ON DELETE CASCADE
        # (ORM-level delete tries to set foreign keys to NULL instead)
        from sqlalchemy import delete

        existing_providers = db_session.query(LLMProvider).all()
        for provider in existing_providers:
            db_session.execute(delete(LLMProvider).where(LLMProvider.id == provider.id))
        db_session.commit()

        provider_view = upsert_llm_provider(
            LLMProviderUpsertRequest(
                name=f"test-llm-provider-{uuid4().hex[:8]}",
                provider=LlmProviderNames.OPENAI,
                api_key=api_key,
                is_public=True,
                model_configurations=[
                    ModelConfigurationUpsertRequest(
                        name="gpt-6-luna",
                        is_visible=True,
                        max_input_tokens=None,
                        display_name="gpt-6-luna",
                    ),
                ],
            ),
            db_session=db_session,
        )

        update_default_model(
            provider_id=provider_view.id,
            model="gpt-6-luna",
            db_session=db_session,
            flow_type=LLMModelFlowType.CHAT,
        )

    def _teardown_common_mocks(self, patches: list) -> None:
        """Stop all patches"""
        for p in patches:
            p.stop()

    @patch("onyx.utils.gpu_utils.fast_gpu_status_request", return_value=False)
    @patch(
        "onyx.document_index.opensearch.opensearch_document_index.OpenSearchIndexPair.hybrid_retrieval",
        return_value=[],
    )
    def test_slack_bot_public_channel_filtering(
        self,
        mock_hybrid_retrieval: Mock,  # noqa: ARG002
        mock_gpu_status: Mock,  # noqa: ARG002
        db_session: Session,
        test_secrets: dict[TestSecret, str],
    ) -> None:
        """Test that slack bot in public channel sees only public channel messages"""
        self._setup_llm_provider(db_session, test_secrets[TestSecret.OPENAI_API_KEY])

        user, persona, federated_connector, slack_bot, slack_channel_config = (
            self._setup_test_environment(db_session)
        )

        channel_id = "C1234567890"  # #general (public)
        channel_name = "general"

        patches, started_patches = self._setup_slack_mocks(channel_name)

        try:
            mock_req = _create_mock_slack_request(
                "search for performance issues", channel_id, slack_bot.id
            )
            mock_client = _create_mock_slack_client(channel_id, slack_bot.id)

            process_message(mock_req, mock_client)

            mock_client.web_client.chat_postMessage.assert_called()
            post_message_calls = mock_client.web_client.chat_postMessage.call_args_list
            last_call = post_message_calls[-1]
            assert last_call[1]["channel"] == channel_id, (
                f"Response should be sent to {channel_id}"
            )

            response_text = last_call[1].get("text", "")
            assert len(response_text) > 0, "Bot should have sent a non-empty response"

            assert hasattr(self, "_captured_filtering_params"), (
                "query_slack should have been called"
            )
            params = self._captured_filtering_params

            assert (
                params["allowed_private_channel"]  # ty: ignore[not-subscriptable]
                is None
            ), "Public channels should not have private channel access"
            assert (
                params["include_dm"] is False  # ty: ignore[not-subscriptable]
            ), "Public channels should not include DMs"
            assert (
                params["channel_name"] == "general"  # ty: ignore[not-subscriptable]
            ), "Should be testing general channel"

        finally:
            self._teardown_common_mocks(patches)

    @patch("onyx.utils.gpu_utils.fast_gpu_status_request", return_value=False)
    @patch(
        "onyx.document_index.opensearch.opensearch_document_index.OpenSearchIndexPair.hybrid_retrieval",
        return_value=[],
    )
    def test_slack_bot_private_channel_filtering(
        self,
        mock_hybrid_retrieval: Mock,  # noqa: ARG002
        mock_gpu_status: Mock,  # noqa: ARG002
        db_session: Session,
        test_secrets: dict[TestSecret, str],
    ) -> None:
        """Test that slack bot in private channel sees private + public channel messages"""
        self._setup_llm_provider(db_session, test_secrets[TestSecret.OPENAI_API_KEY])

        user, persona, federated_connector, slack_bot, slack_channel_config = (
            self._setup_test_environment(db_session)
        )

        channel_id = "C9999999999"  # #dev-team (private)
        channel_name = "dev-team"

        patches, started_patches = self._setup_slack_mocks(channel_name)

        try:
            mock_req = _create_mock_slack_request(
                "search for performance issues", channel_id, slack_bot.id
            )
            mock_client = _create_mock_slack_client(channel_id, slack_bot.id)

            process_message(mock_req, mock_client)

            mock_client.web_client.chat_postMessage.assert_called()
            post_message_calls = mock_client.web_client.chat_postMessage.call_args_list
            last_call = post_message_calls[-1]
            assert last_call[1]["channel"] == channel_id, (
                f"Response should be sent to {channel_id}"
            )

            response_text = last_call[1].get("text", "")
            assert len(response_text) > 0, "Bot should have sent a non-empty response"

            assert hasattr(self, "_captured_filtering_params"), (
                "query_slack should have been called"
            )
            params = self._captured_filtering_params

            assert (
                params["allowed_private_channel"]  # ty: ignore[not-subscriptable]
                == "C9999999999"
            ), "Private channels should have access to their specific private channel"
            assert (
                params["include_dm"] is False  # ty: ignore[not-subscriptable]
            ), "Private channels should not include DMs"
            assert (
                params["channel_name"] == "dev-team"  # ty: ignore[not-subscriptable]
            ), "Should be testing dev-team channel"

        finally:
            self._teardown_common_mocks(patches)

    @patch("onyx.utils.gpu_utils.fast_gpu_status_request", return_value=False)
    @patch(
        "onyx.document_index.opensearch.opensearch_document_index.OpenSearchIndexPair.hybrid_retrieval",
        return_value=[],
    )
    def test_slack_bot_dm_filtering(
        self,
        mock_hybrid_retrieval: Mock,  # noqa: ARG002
        mock_gpu_status: Mock,  # noqa: ARG002
        db_session: Session,
        test_secrets: dict[TestSecret, str],
    ) -> None:
        """Test that slack bot in DM sees all messages (no filtering)"""
        self._setup_llm_provider(db_session, test_secrets[TestSecret.OPENAI_API_KEY])

        user, persona, federated_connector, slack_bot, slack_channel_config = (
            self._setup_test_environment(db_session)
        )

        channel_id = "D1234567890"  # DM
        channel_name = "directmessage"

        patches, started_patches = self._setup_slack_mocks(channel_name)

        try:
            mock_req = _create_mock_slack_request(
                "search for performance issues", channel_id, slack_bot.id
            )
            mock_client = _create_mock_slack_client(channel_id, slack_bot.id)

            process_message(mock_req, mock_client)

            mock_client.web_client.chat_postMessage.assert_called()
            post_message_calls = mock_client.web_client.chat_postMessage.call_args_list
            last_call = post_message_calls[-1]
            assert last_call[1]["channel"] == channel_id, (
                f"Response should be sent to {channel_id}"
            )

            response_text = last_call[1].get("text", "")
            assert len(response_text) > 0, "Bot should have sent a non-empty response"

            assert hasattr(self, "_captured_filtering_params"), (
                "query_slack should have been called"
            )
            params = self._captured_filtering_params

            assert (
                params["allowed_private_channel"]  # ty: ignore[not-subscriptable]
                is None
            ), "DMs should not have private channel access"
            assert (
                params["include_dm"] is True  # ty: ignore[not-subscriptable]
            ), "DMs should include DM messages"
            assert (
                params["channel_name"]  # ty: ignore[not-subscriptable]
                == "directmessage"
            ), "Should be testing directmessage channel"

        finally:
            self._teardown_common_mocks(patches)


@patch("onyx.context.search.federated.slack_search.get_cache_backend")
@patch("onyx.context.search.federated.slack_search.WebClient")
def test_missing_scope_resilience(
    mock_web_client: Mock, mock_redis_client: Mock
) -> None:
    """Test that missing scopes are handled gracefully"""
    # Setup mock Redis client
    mock_redis = MagicMock()
    mock_redis.get.return_value = None  # Cache miss
    mock_redis_client.return_value = mock_redis

    # Setup mock Slack client that simulates missing_scope error
    mock_client_instance = MagicMock()
    mock_web_client.return_value = mock_client_instance

    # Track which channel types were attempted
    attempted_types: list[str] = []

    def mock_conversations_list(
        types: str | None = None,
        **kwargs: Any,  # noqa: ARG001
    ) -> MagicMock:
        if types:
            attempted_types.append(types)

        # First call: all types including mpim -> missing_scope error
        if types and "mpim" in types:
            error_response = {
                "ok": False,
                "error": "missing_scope",
                "needed": "mpim:read",
                "provided": "identify,channels:history,channels:read,groups:read,im:read,search:read",
            }
            raise SlackApiError("missing_scope", error_response)

        # Second call: without mpim -> success
        mock_response = MagicMock()
        mock_response.validate.return_value = None
        mock_response.data = {
            "channels": [
                {
                    "id": "C1234567890",
                    "name": "general",
                    "is_channel": True,
                    "is_private": False,
                    "is_group": False,
                    "is_mpim": False,
                    "is_im": False,
                    "is_member": True,
                },
                {
                    "id": "D9876543210",
                    "name": "",
                    "is_channel": False,
                    "is_private": False,
                    "is_group": False,
                    "is_mpim": False,
                    "is_im": True,
                    "is_member": True,
                },
            ],
            "response_metadata": {},
        }
        return mock_response

    mock_client_instance.conversations_list.side_effect = mock_conversations_list

    # Call the function
    result = fetch_and_cache_channel_metadata(
        access_token="xoxp-test-token",
        team_id="T1234567890",
        include_private=True,
    )

    # Assertions
    # Should have attempted twice: once with mpim, once without
    assert len(attempted_types) == 2, f"Expected 2 attempts, got {len(attempted_types)}"
    assert "mpim" in attempted_types[0], "First attempt should include mpim"
    assert "mpim" not in attempted_types[1], "Second attempt should not include mpim"

    # Should have successfully returned channels despite missing scope
    assert len(result) == 2, f"Expected 2 channels, got {len(result)}"
    assert "C1234567890" in result, "Should have public channel"
    assert "D9876543210" in result, "Should have DM channel"

    # Verify channel metadata structure
    assert result["C1234567890"]["name"] == "general"
    assert result["C1234567890"]["type"] == "public_channel"
    assert result["D9876543210"]["type"] == "im"


@patch("onyx.context.search.federated.slack_search.get_cache_backend")
@patch("onyx.context.search.federated.slack_search.WebClient")
def test_multiple_missing_scopes_resilience(
    mock_web_client: Mock, mock_redis_client: Mock
) -> None:
    """Test handling multiple missing scopes gracefully"""
    # Setup mock Redis client
    mock_redis = MagicMock()
    mock_redis.get.return_value = None  # Cache miss
    mock_redis_client.return_value = mock_redis

    # Setup mock Slack client
    mock_client_instance = MagicMock()
    mock_web_client.return_value = mock_client_instance

    # Track attempts
    attempted_types: list[str] = []

    def mock_conversations_list(
        types: str | None = None,
        **kwargs: Any,  # noqa: ARG001
    ) -> MagicMock:
        if types:
            attempted_types.append(types)

        # First: mpim missing
        if types and "mpim" in types:
            error_response = {
                "ok": False,
                "error": "missing_scope",
                "needed": "mpim:read",
                "provided": "identify,channels:history,channels:read,groups:read",
            }
            raise SlackApiError("missing_scope", error_response)

        # Second: im missing
        if types and "im" in types:
            error_response = {
                "ok": False,
                "error": "missing_scope",
                "needed": "im:read",
                "provided": "identify,channels:history,channels:read,groups:read",
            }
            raise SlackApiError("missing_scope", error_response)

        # Third: success with only public and private channels
        mock_response = MagicMock()
        mock_response.validate.return_value = None
        mock_response.data = {
            "channels": [
                {
                    "id": "C1234567890",
                    "name": "general",
                    "is_channel": True,
                    "is_private": False,
                    "is_group": False,
                    "is_mpim": False,
                    "is_im": False,
                    "is_member": True,
                }
            ],
            "response_metadata": {},
        }
        return mock_response

    mock_client_instance.conversations_list.side_effect = mock_conversations_list

    # Call the function
    result = fetch_and_cache_channel_metadata(
        access_token="xoxp-test-token",
        team_id="T1234567890",
        include_private=True,
    )

    # Should gracefully handle multiple missing scopes
    assert len(attempted_types) == 3, f"Expected 3 attempts, got {len(attempted_types)}"
    assert "mpim" in attempted_types[0], "First attempt should include mpim"
    assert "mpim" not in attempted_types[1], "Second attempt should not include mpim"
    assert "im" in attempted_types[1], "Second attempt should include im"
    assert "im" not in attempted_types[2], "Third attempt should not include im"

    # Should still return available channels
    assert len(result) == 1, f"Expected 1 channel, got {len(result)}"
    assert result["C1234567890"]["name"] == "general"


def test_slack_channel_config_eager_loads_persona(db_session: Session) -> None:
    """Test that fetch_slack_channel_config_for_channel_or_default eagerly loads persona.

    This prevents lazy loading failures when the session context changes later
    in the request handling flow (e.g., in handle_regular_answer).
    """
    from onyx.db.slack_channel_config import (
        fetch_slack_channel_config_for_channel_or_default,
    )

    unique_id = str(uuid4())[:8]

    # Create a persona (using same fields as _create_test_persona_with_slack_config)
    persona = Persona(
        name=f"test_eager_load_persona_{unique_id}",
        description="Test persona for eager loading test",
        system_prompt="You are a helpful assistant.",
        task_prompt="Answer the user's question.",
    )
    db_session.add(persona)
    db_session.flush()

    # Create a slack bot
    slack_bot = SlackBot(
        name=f"Test Bot {unique_id}",
        bot_token=f"xoxb-test-{unique_id}",
        app_token=f"xapp-test-{unique_id}",
        enabled=True,
    )
    db_session.add(slack_bot)
    db_session.flush()

    # Create slack channel config with persona
    channel_name = f"test-channel-{unique_id}"
    slack_channel_config = SlackChannelConfig(
        slack_bot_id=slack_bot.id,
        persona_id=persona.id,
        channel_config={"channel_name": channel_name, "disabled": False},
        enable_auto_filters=False,
        is_default=False,
    )
    db_session.add(slack_channel_config)
    db_session.commit()

    # Fetch the config using the function under test
    fetched_config = fetch_slack_channel_config_for_channel_or_default(
        db_session=db_session,
        slack_bot_id=slack_bot.id,
        channel_name=channel_name,
    )

    assert fetched_config is not None, "Should find the channel config"

    # Check that persona relationship is already loaded (not pending lazy load)
    insp = inspect(fetched_config)
    assert insp is not None, "Should be able to inspect the config"
    assert "persona" not in insp.unloaded, (
        "Persona should be eagerly loaded, not pending lazy load. "
        "This is required to prevent fallback to default persona when "
        "session context changes in handle_regular_answer."
    )

    # Verify the persona is correct
    assert fetched_config.persona is not None, "Persona should not be None"
    assert fetched_config.persona.id == persona.id, "Should load the correct persona"
    assert fetched_config.persona.name == persona.name
