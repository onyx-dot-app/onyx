"""Template create rules that come from the source's class: a source that
needs a content credential, and the content credential's workspace."""

from typing import ClassVar
from unittest.mock import MagicMock, patch

import pytest

from ee.onyx.personal_index import templates as templates_module
from ee.onyx.server.personal_index.models import TemplateCreateRequest
from onyx.configs.constants import DocumentSource
from onyx.connectors.mock_connector.connector import MockConnector
from onyx.connectors.models import InputType
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError


def _request(content_credential_id: int | None = None) -> TemplateCreateRequest:
    return TemplateCreateRequest(
        name="pi-template",
        source=DocumentSource.MOCK_CONNECTOR,
        input_type=InputType.POLL,
        connector_specific_config={},
        integration_id=1,
        content_credential_id=content_credential_id,
    )


class _WorkspaceConnector(MockConnector):
    workspace: ClassVar[str | None] = "workspace-a"

    def personal_index_workspace(self) -> str | None:
        return self.workspace


def test_a_source_that_needs_a_content_credential_is_refused_without_one() -> None:
    with (
        patch.object(
            templates_module, "requires_content_credential", return_value=True
        ),
        pytest.raises(OnyxError) as exc,
    ):
        templates_module._validate_content_credential(
            MagicMock(), _request(), MagicMock()
        )
    assert exc.value.error_code == OnyxErrorCode.INVALID_INPUT


def test_a_source_without_the_flag_needs_no_content_credential() -> None:
    with patch.object(
        templates_module, "requires_content_credential", return_value=False
    ):
        assert (
            templates_module._validate_content_credential(
                MagicMock(), _request(), MagicMock()
            )
            is None
        )


def test_the_content_credential_passes_the_credential_use_rule() -> None:
    """The rule runs before anything builds a connector with the
    credential."""
    refusal = OnyxError(OnyxErrorCode.INSUFFICIENT_PERMISSIONS, "refused")
    credential = MagicMock(
        id=5, source=DocumentSource.MOCK_CONNECTOR, integration_connection_id=None
    )
    admin = MagicMock()
    with (
        patch.object(
            templates_module, "supports_content_credential", return_value=True
        ),
        patch.object(
            templates_module,
            "fetch_credential_by_id_for_user",
            return_value=credential,
        ),
        patch.object(
            templates_module, "assert_user_can_use_credential", side_effect=refusal
        ) as use_rule,
        pytest.raises(OnyxError) as exc,
    ):
        templates_module._validate_content_credential(MagicMock(), _request(5), admin)

    assert exc.value is refusal
    assert use_rule.call_args.kwargs["user"] is admin
    assert use_rule.call_args.kwargs["credential"] is credential
    assert use_rule.call_args.kwargs["connector_specific_config"] == {}


def test_the_content_workspace_comes_from_the_content_credential() -> None:
    with (
        patch.object(templates_module, "reports_workspace", return_value=True),
        patch.object(
            templates_module,
            "instantiate_connector_isolated",
            return_value=(_WorkspaceConnector("localhost", 1), {}),
        ) as instantiate,
    ):
        workspace = templates_module._content_workspace(_request(5), 5)

    assert workspace == "workspace-a"
    assert instantiate.call_args.kwargs["credential_id"] == 5


def test_a_source_that_reports_no_workspace_is_not_called() -> None:
    with (
        patch.object(templates_module, "reports_workspace", return_value=False),
        patch.object(templates_module, "instantiate_connector_isolated") as instantiate,
    ):
        assert templates_module._content_workspace(_request(5), 5) is None
    instantiate.assert_not_called()


def test_a_workspace_read_that_fails_refuses_the_template() -> None:
    with (
        patch.object(templates_module, "reports_workspace", return_value=True),
        patch.object(
            templates_module,
            "instantiate_connector_isolated",
            side_effect=RuntimeError("source down"),
        ),
        pytest.raises(OnyxError) as exc,
    ):
        templates_module._content_workspace(_request(5), 5)
    assert exc.value.error_code == OnyxErrorCode.INVALID_INPUT
