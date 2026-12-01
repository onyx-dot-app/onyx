"""Unit tests for the playground's refusal of recursive web crawls."""

import pydantic
import pytest

from onyx.connectors.exceptions import ConnectorValidationError
from onyx.connectors.web.config import WebConnectorConfig
from onyx.connectors.web.connector import WebConnector

BASE_URL = "https://example.com"


@pytest.fixture
def playground(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("onyx.server.playground.IS_PLAYGROUND", True)


@pytest.mark.usefixtures("playground")
def test_config_refuses_a_recursive_crawl_on_the_playground() -> None:
    with pytest.raises(pydantic.ValidationError, match="playground limit"):
        WebConnectorConfig.model_validate(
            {"base_url": BASE_URL, "web_connector_type": "recursive"}
        )


@pytest.mark.usefixtures("playground")
def test_config_refuses_the_default_mode_on_the_playground() -> None:
    """The default mode is recursive, so a config without the key is refused too."""
    with pytest.raises(pydantic.ValidationError, match="playground limit"):
        WebConnectorConfig.model_validate({"base_url": BASE_URL})


@pytest.mark.usefixtures("playground")
@pytest.mark.parametrize("mode", ["single", "sitemap"])
def test_config_allows_the_other_modes_on_the_playground(mode: str) -> None:
    config = WebConnectorConfig.model_validate(
        {"base_url": BASE_URL, "web_connector_type": mode}
    )
    assert config.web_connector_type == mode


@pytest.mark.usefixtures("playground")
def test_connector_refuses_a_recursive_crawl_on_the_playground() -> None:
    with pytest.raises(ConnectorValidationError, match="playground limit"):
        WebConnector(base_url=BASE_URL, web_connector_type="recursive")


def test_recursive_crawl_is_allowed_off_the_playground(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("onyx.server.playground.IS_PLAYGROUND", False)
    config = WebConnectorConfig.model_validate({"base_url": BASE_URL})
    assert config.web_connector_type == "recursive"
    assert WebConnector(base_url=BASE_URL).recursive
