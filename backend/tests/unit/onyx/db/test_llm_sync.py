"""Tests for LLM provider model sync functionality."""

from unittest.mock import MagicMock, patch

import pytest

from onyx.db.enums import LLMModelFlowType, LLMProviderPurpose, ModelRole
from onyx.db.llm import _model_protocol_flows, sync_model_configurations
from onyx.llm.constants import LlmProviderNames
from onyx.server.manage.llm.models import SyncModelEntry


def _make_existing_model(name: str, flow_types: list[LLMModelFlowType]) -> MagicMock:
    model = MagicMock()
    model.id = 42
    model.name = name
    model.llm_model_flow_types = flow_types
    model.stored_flow_types = flow_types
    return model


@pytest.mark.parametrize("stored", [None, {LLMModelFlowType.CHAT}])
def test_custom_name_does_not_remove_chat_capability(
    stored: set[LLMModelFlowType] | None,
) -> None:
    assert _model_protocol_flows(
        "ollama", "instructor-chat", stored, LLMProviderPurpose.CHAT
    ) == {LLMModelFlowType.CHAT}


@pytest.mark.parametrize("provider", ["openrouter", "vercel_ai_gateway"])
def test_unselected_discovered_model_does_not_gain_chat_on_save(provider: str) -> None:
    assert (
        _model_protocol_flows(
            provider, "vendor/evaluation", set(), LLMProviderPurpose.CHAT
        )
        == set()
    )


def test_decision_discovery_does_not_select_model() -> None:
    assert _model_protocol_flows(
        "openrouter",
        "vendor/decision",
        {LLMModelFlowType.CHAT},
        LLMProviderPurpose.CHAT,
    ) == {LLMModelFlowType.CHAT}


def test_decision_row_keeps_decision_flow() -> None:
    assert _model_protocol_flows(
        "vercel_ai_gateway",
        "openai/gpt-6-luna-decisions",
        {LLMModelFlowType.DECISION},
        LLMProviderPurpose.DECISION,
    ) == {LLMModelFlowType.DECISION}


def test_chat_only_type_never_keeps_other_sections_flows() -> None:
    assert _model_protocol_flows(
        "anthropic",
        "claude-haiku-4-5",
        {LLMModelFlowType.CHAT, LLMModelFlowType.DECISION, LLMModelFlowType.STT},
        LLMProviderPurpose.CHAT,
    ) == {LLMModelFlowType.CHAT}


def test_merged_row_holds_every_kind_its_type_offers() -> None:
    """OpenAI's chat row is its one provider: it holds decision and voice
    capabilities. A catalog model's come from the catalog, so a stored flow
    the catalog lacks does not add one."""
    flows = {LLMModelFlowType.CHAT, LLMModelFlowType.DECISION, LLMModelFlowType.STT}
    assert _model_protocol_flows(
        "openai", "gpt-6-luna", flows, LLMProviderPurpose.CHAT
    ) == {LLMModelFlowType.CHAT, LLMModelFlowType.DECISION}
    assert _model_protocol_flows(
        "openai", "whisper-1", None, LLMProviderPurpose.CHAT
    ) == {LLMModelFlowType.STT}
    assert _model_protocol_flows(
        "openai", "gpt-6-luna", None, LLMProviderPurpose.CHAT
    ) == {LLMModelFlowType.CHAT, LLMModelFlowType.DECISION}


def test_voice_row_takes_only_voice_flows_from_the_catalog() -> None:
    assert _model_protocol_flows(
        "openai", "whisper-1", None, LLMProviderPurpose.VOICE
    ) == {LLMModelFlowType.STT}
    assert (
        _model_protocol_flows("openai", "gpt-6-luna", None, LLMProviderPurpose.VOICE)
        == set()
    )


class TestSyncModelConfigurations:
    """Tests for sync_model_configurations function."""

    @pytest.mark.parametrize(
        "purpose", [LLMProviderPurpose.DECISION, LLMProviderPurpose.VOICE]
    )
    def test_skips_rows_that_are_not_chat(self, purpose: LLMProviderPurpose) -> None:
        provider = MagicMock()
        provider.id = 1
        provider.provider = "openrouter"
        provider.model_configurations = []
        provider.purpose = purpose
        session = MagicMock()
        with patch(
            "onyx.db.llm.fetch_existing_llm_provider_by_id", return_value=provider
        ):
            result = sync_model_configurations(
                session,
                1,
                [SyncModelEntry(name="vendor/chat", display_name="Chat")],
            )
        assert result == 0
        session.execute.assert_not_called()
        session.commit.assert_not_called()

    def test_chat_row_skips_new_decision_only_models(self) -> None:
        provider = MagicMock()
        provider.id = 1
        provider.provider = "openrouter"
        provider.model_configurations = []
        provider.purpose = LLMProviderPurpose.CHAT
        session = MagicMock()
        with patch(
            "onyx.db.llm.fetch_existing_llm_provider_by_id", return_value=provider
        ):
            result = sync_model_configurations(
                session,
                1,
                [
                    SyncModelEntry(
                        name="vendor/decision",
                        display_name="Decision",
                        supports_chat=False,
                        supports_decisions=True,
                    )
                ],
            )
        assert result == 0
        session.commit.assert_not_called()

    def test_discovery_fills_in_the_base_model_of_an_existing_deployment(
        self,
    ) -> None:
        existing = _make_existing_model("gpt-5-test", [LLMModelFlowType.CHAT])
        existing.base_model = None
        provider = MagicMock()
        provider.id = 1
        provider.provider = "azure"
        provider.model_configurations = [existing]
        provider.purpose = LLMProviderPurpose.CHAT
        session = MagicMock()
        with patch(
            "onyx.db.llm.fetch_existing_llm_provider_by_id", return_value=provider
        ):
            sync_model_configurations(
                session,
                1,
                [
                    SyncModelEntry(
                        name="gpt-5-test", base_model="gpt-5", display_name="gpt-5-test"
                    )
                ],
            )
        assert existing.base_model == "gpt-5"
        session.commit.assert_called_once()

    def test_image_deployment_refreshes_an_existing_row_and_adds_none(
        self,
    ) -> None:
        existing = _make_existing_model("team-images", [])
        existing.base_model = "gpt-image-1"
        provider = MagicMock()
        provider.id = 1
        provider.provider = "azure"
        provider.model_configurations = [existing]
        provider.purpose = LLMProviderPurpose.CHAT
        session = MagicMock()
        with (
            patch(
                "onyx.db.llm.fetch_existing_llm_provider_by_id", return_value=provider
            ),
            patch("onyx.db.llm.insert_new_model_configurations__no_commit") as insert,
        ):
            sync_model_configurations(
                session,
                1,
                [
                    SyncModelEntry(
                        name="team-images",
                        base_model="gpt-image-1.5",
                        display_name="team-images",
                        supports_chat=False,
                        supports_image_generation=True,
                    ),
                    SyncModelEntry(
                        name="other-images",
                        base_model="gpt-image-1",
                        display_name="other-images",
                        supports_chat=False,
                        supports_image_generation=True,
                    ),
                ],
            )
        assert existing.base_model == "gpt-image-1.5"
        assert all(not call.args[2] for call in insert.call_args_list)

    def test_discovery_adds_chat_to_existing_decision_model(self) -> None:
        provider = MagicMock()
        provider.id = 1
        provider.provider = "openrouter"
        provider.model_configurations = [
            _make_existing_model("vendor/dual", [LLMModelFlowType.DECISION])
        ]
        provider.purpose = LLMProviderPurpose.CHAT
        session = MagicMock()
        with patch(
            "onyx.db.llm.fetch_existing_llm_provider_by_id", return_value=provider
        ):
            result = sync_model_configurations(
                session,
                1,
                [
                    SyncModelEntry(
                        name="vendor/dual",
                        display_name="Dual",
                        supports_chat=True,
                        supports_decisions=True,
                    )
                ],
            )
        assert result == 0
        assert session.execute.call_count == 1
        assert session.execute.call_args.args[0].compile().params == {
            "model_configuration_id": 42,
            "llm_model_flow_type": LLMModelFlowType.CHAT,
        }
        session.commit.assert_called_once()

    def test_keeps_chat_capability_when_model_holds_chat_default(self) -> None:
        provider = MagicMock()
        provider.id = 1
        provider.provider = "openrouter"
        provider.model_configurations = [
            _make_existing_model("vendor/decision", [LLMModelFlowType.CHAT])
        ]
        provider.purpose = LLMProviderPurpose.CHAT
        session = MagicMock()
        with (
            patch(
                "onyx.db.llm.fetch_existing_llm_provider_by_id",
                return_value=provider,
            ),
            patch(
                "onyx.db.llm.fetch_roles_by_model_id",
                return_value={42: {ModelRole.CHAT}},
            ),
        ):
            result = sync_model_configurations(
                session,
                1,
                [
                    SyncModelEntry(
                        name="vendor/decision",
                        display_name="Decision",
                        supports_chat=False,
                        supports_decisions=True,
                    )
                ],
            )

        assert result == 0
        session.execute.assert_not_called()
        session.commit.assert_not_called()

    def test_inserts_new_models(self) -> None:
        """Test that new models are inserted."""
        mock_provider = MagicMock()
        mock_provider.id = 1
        mock_provider.model_configurations = []
        mock_provider.purpose = LLMProviderPurpose.CHAT

        mock_session = MagicMock()

        with patch(
            "onyx.db.llm.fetch_existing_llm_provider_by_id", return_value=mock_provider
        ):
            models = [
                SyncModelEntry(
                    name="gpt-4",
                    display_name="GPT-4",
                    max_input_tokens=128000,
                    supports_image_input=True,
                ),
                SyncModelEntry(
                    name="gpt-6-sol",
                    display_name="GPT-6 Sol",
                    max_input_tokens=128000,
                    supports_image_input=True,
                ),
            ]

            mock_session.execute.return_value.all.return_value = [
                (1, "gpt-4"),
                (2, "gpt-6-sol"),
            ]

            result = sync_model_configurations(
                db_session=mock_session,
                provider_id=1,
                models=models,
            )

            assert result == 2  # Two new models
            assert mock_session.execute.call_count == 2
            mock_session.commit.assert_called_once()

    def test_skips_existing_models(self) -> None:
        """Existing models with up-to-date flows are left untouched."""
        mock_existing_model = _make_existing_model(
            "gpt-4", [LLMModelFlowType.CHAT, LLMModelFlowType.VISION]
        )

        mock_provider = MagicMock()
        mock_provider.id = 1
        mock_provider.model_configurations = [mock_existing_model]
        mock_provider.purpose = LLMProviderPurpose.CHAT

        mock_session = MagicMock()

        with patch(
            "onyx.db.llm.fetch_existing_llm_provider_by_id", return_value=mock_provider
        ):
            models = [
                SyncModelEntry(
                    name="gpt-4",  # Existing - should be skipped
                    display_name="GPT-4",
                    max_input_tokens=128000,
                    supports_image_input=True,
                ),
                SyncModelEntry(
                    name="gpt-6-sol",  # New - should be inserted
                    display_name="GPT-6 Sol",
                    max_input_tokens=128000,
                    supports_image_input=True,
                ),
            ]

            mock_session.execute.return_value.all.return_value = [(2, "gpt-6-sol")]

            result = sync_model_configurations(
                db_session=mock_session,
                provider_id=1,
                models=models,
            )

            assert result == 1  # Only one new model
            assert mock_session.execute.call_count == 2

    def test_no_commit_when_no_new_models(self) -> None:
        """Test that commit is not called when nothing new or upgraded."""
        mock_existing_model = _make_existing_model(
            "gpt-4", [LLMModelFlowType.CHAT, LLMModelFlowType.VISION]
        )

        mock_provider = MagicMock()
        mock_provider.id = 1
        mock_provider.model_configurations = [mock_existing_model]
        mock_provider.purpose = LLMProviderPurpose.CHAT

        mock_session = MagicMock()

        with patch(
            "onyx.db.llm.fetch_existing_llm_provider_by_id", return_value=mock_provider
        ):
            models = [
                SyncModelEntry(
                    name="gpt-4",  # Already exists
                    display_name="GPT-4",
                    max_input_tokens=128000,
                    supports_image_input=True,
                ),
            ]

            result = sync_model_configurations(
                db_session=mock_session,
                provider_id=1,
                models=models,
            )

            assert result == 0
            mock_session.commit.assert_not_called()

    def test_fills_missing_max_input_tokens_on_existing_model(self) -> None:
        existing = _make_existing_model("vendor/chat", [LLMModelFlowType.CHAT])
        existing.max_input_tokens = None
        provider = MagicMock()
        provider.id = 1
        provider.model_configurations = [existing]
        provider.purpose = LLMProviderPurpose.CHAT
        session = MagicMock()

        with patch(
            "onyx.db.llm.fetch_existing_llm_provider_by_id", return_value=provider
        ):
            sync_model_configurations(
                db_session=session,
                provider_id=1,
                models=[
                    SyncModelEntry(
                        name="vendor/chat",
                        display_name="Chat",
                        max_input_tokens=1048576,
                    )
                ],
            )

        assert existing.max_input_tokens == 1048576
        session.commit.assert_called_once()

    @pytest.mark.parametrize("listed", [-1, 0, 2**31])
    def test_does_not_fill_unusable_max_input_tokens(self, listed: int) -> None:
        existing = _make_existing_model("vendor/chat", [LLMModelFlowType.CHAT])
        existing.max_input_tokens = None
        provider = MagicMock()
        provider.id = 1
        provider.model_configurations = [existing]
        provider.purpose = LLMProviderPurpose.CHAT
        session = MagicMock()

        with patch(
            "onyx.db.llm.fetch_existing_llm_provider_by_id", return_value=provider
        ):
            sync_model_configurations(
                db_session=session,
                provider_id=1,
                models=[
                    SyncModelEntry(
                        name="vendor/chat", display_name="Chat", max_input_tokens=listed
                    )
                ],
            )

        assert existing.max_input_tokens is None
        session.commit.assert_not_called()

    def test_keeps_stored_max_input_tokens_on_existing_model(self) -> None:
        existing = _make_existing_model("vendor/chat", [LLMModelFlowType.CHAT])
        existing.max_input_tokens = 200000
        provider = MagicMock()
        provider.id = 1
        provider.model_configurations = [existing]
        provider.purpose = LLMProviderPurpose.CHAT
        session = MagicMock()

        with patch(
            "onyx.db.llm.fetch_existing_llm_provider_by_id", return_value=provider
        ):
            sync_model_configurations(
                db_session=session,
                provider_id=1,
                models=[
                    SyncModelEntry(
                        name="vendor/chat",
                        display_name="Chat",
                        max_input_tokens=1048576,
                    )
                ],
            )

        assert existing.max_input_tokens == 200000
        session.commit.assert_not_called()

    @pytest.mark.parametrize(
        "provider_name", [LlmProviderNames.OLLAMA_CHAT, LlmProviderNames.BEDROCK]
    )
    def test_does_not_fill_max_input_tokens_on_existing_model_for(
        self, provider_name: str
    ) -> None:
        existing = _make_existing_model("vendor/chat", [LLMModelFlowType.CHAT])
        existing.max_input_tokens = None
        provider = MagicMock()
        provider.id = 1
        provider.provider = provider_name
        provider.model_configurations = [existing]
        provider.purpose = LLMProviderPurpose.CHAT
        session = MagicMock()

        with patch(
            "onyx.db.llm.fetch_existing_llm_provider_by_id", return_value=provider
        ):
            sync_model_configurations(
                db_session=session,
                provider_id=1,
                models=[
                    SyncModelEntry(
                        name="vendor/chat", display_name="Chat", max_input_tokens=32000
                    )
                ],
            )

        assert existing.max_input_tokens is None
        session.commit.assert_not_called()

    def test_raises_on_missing_provider(self) -> None:
        """Test that ValueError is raised when provider not found."""
        mock_session = MagicMock()

        with patch("onyx.db.llm.fetch_existing_llm_provider_by_id", return_value=None):
            with pytest.raises(ValueError, match="not found"):
                sync_model_configurations(
                    db_session=mock_session,
                    provider_id=999,
                    models=[SyncModelEntry(name="model", display_name="Model")],
                )

    def test_inserts_reasoning_flow_when_supports_reasoning(self) -> None:
        """Test that a REASONING flow row is created when supports_reasoning=True."""
        mock_provider = MagicMock()
        mock_provider.id = 1
        mock_provider.model_configurations = []
        mock_provider.purpose = LLMProviderPurpose.CHAT

        mock_session = MagicMock()

        with patch(
            "onyx.db.llm.fetch_existing_llm_provider_by_id", return_value=mock_provider
        ):
            models = [
                SyncModelEntry(
                    name="deepseek-r1",
                    display_name="DeepSeek R1",
                    max_input_tokens=65536,
                    supports_image_input=True,
                    supports_reasoning=True,
                ),
            ]

            mock_session.execute.return_value.all.return_value = [(1, "deepseek-r1")]

            result = sync_model_configurations(
                db_session=mock_session,
                provider_id=1,
                models=models,
            )

            assert result == 1
            assert mock_session.execute.call_count == 2
            inserted_flow_types = {
                value
                for call in mock_session.execute.call_args_list
                for key, value in call.args[0].compile().params.items()
                if key.startswith("llm_model_flow_type")
            }
            assert inserted_flow_types == {
                LLMModelFlowType.CHAT,
                LLMModelFlowType.VISION,
                LLMModelFlowType.REASONING,
            }
            mock_session.commit.assert_called_once()

    def test_handles_missing_optional_fields(self) -> None:
        """Test that optional fields default correctly."""
        mock_provider = MagicMock()
        mock_provider.id = 1
        mock_provider.model_configurations = []
        mock_provider.purpose = LLMProviderPurpose.CHAT

        mock_session = MagicMock()

        with patch(
            "onyx.db.llm.fetch_existing_llm_provider_by_id", return_value=mock_provider
        ):
            # Model with only required fields (max_input_tokens and supports_image_input default)
            models = [
                SyncModelEntry(
                    name="model-1",
                    display_name="Model 1",
                ),
            ]

            result = sync_model_configurations(
                db_session=mock_session,
                provider_id=1,
                models=models,
            )

            assert result == 1
            call_args = mock_session.execute.call_args
            assert call_args is not None

    def test_upgrades_existing_model_vision_flow(self) -> None:
        """Existing model gains a VISION flow when the source newly reports it.

        Repairs rows synced before the source exposed vision (e.g. a Bifrost
        model added before vision detection resolved correctly). Returns 0 new
        models but commits the added flow.
        """
        mock_existing_model = _make_existing_model("gemini", [LLMModelFlowType.CHAT])

        mock_provider = MagicMock()
        mock_provider.id = 1
        mock_provider.model_configurations = [mock_existing_model]
        mock_provider.purpose = LLMProviderPurpose.CHAT

        mock_session = MagicMock()

        with patch(
            "onyx.db.llm.fetch_existing_llm_provider_by_id", return_value=mock_provider
        ):
            models = [
                SyncModelEntry(
                    name="gemini",
                    display_name="Gemini",
                    supports_image_input=True,
                ),
            ]

            result = sync_model_configurations(
                db_session=mock_session,
                provider_id=1,
                models=models,
            )

            assert result == 0  # No new models, only an upgraded flow
            assert mock_session.execute.call_count == 1  # One VISION flow insert
            mock_session.commit.assert_called_once()

    def test_marks_existing_model_as_router(self) -> None:
        """An existing row gains is_router when the source newly reports it
        (e.g. a row synced before router detection existed). Returns 0 new
        models but commits the flag."""
        mock_existing_model = _make_existing_model(
            "openrouter/auto", [LLMModelFlowType.CHAT]
        )
        mock_existing_model.is_router = False

        mock_provider = MagicMock()
        mock_provider.id = 1
        mock_provider.model_configurations = [mock_existing_model]
        mock_provider.purpose = LLMProviderPurpose.CHAT

        mock_session = MagicMock()

        with patch(
            "onyx.db.llm.fetch_existing_llm_provider_by_id", return_value=mock_provider
        ):
            models = [
                SyncModelEntry(
                    name="openrouter/auto",
                    display_name="Auto Router",
                    is_router=True,
                ),
            ]

            result = sync_model_configurations(
                db_session=mock_session,
                provider_id=1,
                models=models,
            )

            assert result == 0
            assert mock_existing_model.is_router is True
            mock_session.commit.assert_called_once()

    def test_does_not_remove_flows(self) -> None:
        """Capability flags are only added, never removed: a model that already
        has VISION keeps it even if the source omits it this fetch."""
        mock_existing_model = _make_existing_model(
            "gemini", [LLMModelFlowType.CHAT, LLMModelFlowType.VISION]
        )

        mock_provider = MagicMock()
        mock_provider.id = 1
        mock_provider.model_configurations = [mock_existing_model]
        mock_provider.purpose = LLMProviderPurpose.CHAT

        mock_session = MagicMock()

        with patch(
            "onyx.db.llm.fetch_existing_llm_provider_by_id", return_value=mock_provider
        ):
            models = [
                SyncModelEntry(
                    name="gemini",
                    display_name="Gemini",
                    supports_image_input=False,
                ),
            ]

            result = sync_model_configurations(
                db_session=mock_session,
                provider_id=1,
                models=models,
            )

            assert result == 0
            mock_session.execute.assert_not_called()
            mock_session.commit.assert_not_called()
