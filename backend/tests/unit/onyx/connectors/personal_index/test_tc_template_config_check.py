"""Template create and edit build the template's connector with its config
and its integration (``check_template_config``), with no source call, so a
connector that refuses that pair refuses the template, not its first index."""

from typing import Any
from unittest.mock import patch

import pytest

from onyx.configs.constants import DocumentSource
from onyx.connectors.exceptions import ConnectorValidationError
from onyx.connectors.mock_connector.connector import MockConnector
from onyx.connectors.models import InputType
from onyx.connectors.personal_index import build
from onyx.connectors.personal_index.build import check_template_config
from onyx.connectors.personal_index.token_source import IntegrationTokenSource

_ALLOWED_INTEGRATION_ID = 7
_CONFIG: dict[str, Any] = {"mock_server_host": "mock", "mock_server_port": 8001}


class _HostBoundConnector(MockConnector):
    """Refuses a token source of any integration but one, as a connector
    that compares the integration's OAuth host with its config does."""

    seen: list[IntegrationTokenSource] = []

    def set_integration_token_source(
        self, token_source: IntegrationTokenSource
    ) -> None:
        type(self).seen.append(token_source)
        if token_source.integration_id != _ALLOWED_INTEGRATION_ID:
            raise ConnectorValidationError(
                "The integration's OAuth host is not the instance URL."
            )
        super().set_integration_token_source(token_source)


@pytest.fixture(autouse=True)
def host_bound_connector() -> Any:
    _HostBoundConnector.seen = []
    with patch.object(
        build, "identify_connector_class", return_value=_HostBoundConnector
    ):
        yield


def test_a_config_that_the_connector_accepts_passes() -> None:
    check_template_config(
        DocumentSource.MOCK_CONNECTOR, InputType.POLL, _CONFIG, _ALLOWED_INTEGRATION_ID
    )
    (token_source,) = _HostBoundConnector.seen
    assert token_source.integration_id == _ALLOWED_INTEGRATION_ID
    # The check has no user: the token source gives no token.
    with pytest.raises(RuntimeError):
        token_source.get_access_token()


def test_the_connectors_refusal_is_raised() -> None:
    with pytest.raises(ConnectorValidationError, match="OAuth host"):
        check_template_config(DocumentSource.MOCK_CONNECTOR, InputType.POLL, _CONFIG, 8)


def test_a_config_that_does_not_build_the_connector_is_a_value_error() -> None:
    with pytest.raises(ValueError):
        check_template_config(
            DocumentSource.MOCK_CONNECTOR,
            InputType.POLL,
            {"no_such_setting": True},
            _ALLOWED_INTEGRATION_ID,
        )


def test_a_source_without_the_recheck_interface_has_nothing_to_check() -> None:
    with patch.object(build, "identify_connector_class", return_value=object):
        check_template_config(
            DocumentSource.WEB, InputType.POLL, {}, _ALLOWED_INTEGRATION_ID
        )
