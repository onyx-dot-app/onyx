"""Search and URL tool availability with and without a vector database."""

from unittest.mock import MagicMock, patch

APP_CONFIGS_MODULE = "onyx.configs.app_configs"
OPEN_URL_MODULE = "onyx.tools.tool_implementations.open_url.open_url_tool"


class TestSearchToolAvailability:
    @patch(f"{APP_CONFIGS_MODULE}.DISABLE_VECTOR_DB", True)
    def test_unavailable_when_vector_db_disabled(self) -> None:
        from onyx.tools.tool_implementations.search.search_tool import SearchTool

        assert SearchTool.is_available(MagicMock()) is False

    @patch("onyx.db.connector.check_user_files_exist", return_value=True)
    @patch(
        "onyx.tools.tool_implementations.search.search_tool.check_federated_connectors_exist",
        return_value=False,
    )
    @patch(
        "onyx.tools.tool_implementations.search.search_tool.check_connectors_exist",
        return_value=False,
    )
    @patch(f"{APP_CONFIGS_MODULE}.DISABLE_VECTOR_DB", False)
    def test_available_when_vector_db_enabled_and_files_exist(
        self,
        mock_connectors: MagicMock,  # noqa: ARG002
        mock_federated: MagicMock,  # noqa: ARG002
        mock_user_files: MagicMock,  # noqa: ARG002
    ) -> None:
        from onyx.tools.tool_implementations.search.search_tool import SearchTool

        assert SearchTool.is_available(MagicMock()) is True


class TestOpenURLToolAvailability:
    @patch(f"{OPEN_URL_MODULE}.DISABLE_VECTOR_DB", True)
    def test_available_when_vector_db_disabled(self) -> None:
        from onyx.tools.tool_implementations.open_url.open_url_tool import OpenURLTool

        assert OpenURLTool.is_available(MagicMock()) is True

    @patch(f"{OPEN_URL_MODULE}.DISABLE_VECTOR_DB", False)
    def test_available_when_vector_db_enabled(self) -> None:
        from onyx.tools.tool_implementations.open_url.open_url_tool import OpenURLTool

        assert OpenURLTool.is_available(MagicMock()) is True


class TestValidateVectorDbKnowledge:
    @patch(
        "onyx.server.features.persona.api.DISABLE_VECTOR_DB",
        False,
    )
    def test_allows_everything_when_vector_db_enabled(self) -> None:
        from onyx.server.features.persona.api import _validate_vector_db_knowledge

        request = MagicMock()
        request.document_set_ids = [1, 2]
        request.hierarchy_node_ids = [3]
        request.document_ids = ["doc-x"]

        _validate_vector_db_knowledge(request)
