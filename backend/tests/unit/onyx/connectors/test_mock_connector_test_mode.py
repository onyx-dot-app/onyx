"""The mock connector is a test fixture: the registry has it only in test
mode, so outside test mode no connector of the source is created or run."""

import importlib.util

import pytest

from onyx.configs import app_configs
from onyx.configs.constants import DocumentSource
from onyx.connectors.mock_connector.config import MockConnectorConfig
from onyx.connectors.models import InputType
from onyx.connectors.registry import CONNECTOR_CLASS_MAP, ConnectorMapping
from onyx.server.documents.connector import _validate_connector_request
from onyx.server.documents.models import ConnectorBase


def _mock_connector_request() -> ConnectorBase:
    return ConnectorBase(
        name="mock",
        source=DocumentSource.MOCK_CONNECTOR,
        input_type=InputType.POLL,
        connector_specific_config={
            "mock_server_host": "localhost",
            "mock_server_port": 8001,
        },
    )


@pytest.mark.parametrize("test_mode", [False, True])
def test_registry_has_mock_connector_only_in_test_mode(
    monkeypatch: pytest.MonkeyPatch, test_mode: bool
) -> None:
    monkeypatch.setattr(app_configs, "INTEGRATION_TESTS_MODE", test_mode)
    spec = importlib.util.find_spec("onyx.connectors.registry")
    assert spec is not None and spec.loader is not None
    registry = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(registry)

    assert (DocumentSource.MOCK_CONNECTOR in registry.CONNECTOR_CLASS_MAP) is test_mode


def test_unregistered_mock_connector_is_not_created(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delitem(
        CONNECTOR_CLASS_MAP, DocumentSource.MOCK_CONNECTOR, raising=False
    )

    with pytest.raises(ValueError, match="only in test mode"):
        _validate_connector_request(_mock_connector_request())


def test_registered_mock_connector_is_created(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setitem(
        CONNECTOR_CLASS_MAP,
        DocumentSource.MOCK_CONNECTOR,
        ConnectorMapping(
            module_path="onyx.connectors.mock_connector.connector",
            class_name="MockConnector",
            config_class=MockConnectorConfig,
        ),
    )

    _validate_connector_request(_mock_connector_request())
