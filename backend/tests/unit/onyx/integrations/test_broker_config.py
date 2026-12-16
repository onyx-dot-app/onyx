import base64
from pathlib import Path
from unittest.mock import Mock

import pytest

from onyx.db.enums import (
    IntegrationAuthMethod,
    IntegrationKind,
    IntegrationOAuthProviderMode,
)
from onyx.db.models import Integration
from onyx.integrations import broker_config as config
from onyx.integrations import broker_flow as flow
from onyx.integrations import integration_catalog as catalog

ORIGIN = "https://my.example.com"


def test_identity(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "identity"
    public = config.create_identity(path, "paid", ORIGIN)
    assert set(public) == {"origin", "tenant_id", "public_key"}
    assert path.stat().st_mode & 0o077 == 0
    with pytest.raises(FileExistsError):
        config.create_identity(path, "paid", ORIGIN)
    monkeypatch.setattr(config, "is_ee_available", lambda: True)
    monkeypatch.setattr(config, "ENCRYPTION_KEY_SECRET", "")
    monkeypatch.setattr(config, "ENCRYPTION_WRITE_KEY_ID", "")
    assert config.load_client(str(path), ORIGIN, False) is None
    monkeypatch.setattr(config, "ENCRYPTION_WRITE_KEY_ID", "key")
    client = config.load_client(str(path), ORIGIN + "/", False)
    assert client and client.key.public_key().public_bytes_raw() == base64.b64decode(
        public["public_key"]
    )
    assert config.load_client(str(path), ORIGIN, True) is None
    assert config.load_client(str(path), ORIGIN + ".other", False) is None
    path.write_text("invalid")
    assert config.load_client(str(path), ORIGIN, False) is None


def test_enrollment_only_enables_google(monkeypatch: pytest.MonkeyPatch) -> None:
    client = Mock()
    monkeypatch.setattr(config, "CLIENT", client)
    monkeypatch.setattr(flow, "CLIENT", client)
    monkeypatch.setattr(catalog, "MULTI_TENANT", False)
    google = catalog.CATALOG["google_workspace"]
    assert catalog.managed_client_available(google)
    assert catalog.onyx_client(google) is None
    assert not any(
        catalog.managed_client_available(e)
        for e in catalog.CATALOG.values()
        if e.key != google.key
    )
    products = {p.key: p.url for p in google.products}
    assert catalog.onyx_client_serves(google, [products["gmail"]])
    assert not catalog.onyx_client_serves(google, [products["tasks"]])
    integration = Integration(
        id=12, kind=IntegrationKind.MCP, auth_method=IntegrationAuthMethod.OAUTH2
    )
    oauth = Mock(provider_mode=IntegrationOAuthProviderMode.ONYX)
    server = Mock(enabled=True, server_url=products["gmail"])
    monkeypatch.setattr(flow, "list_mcp_servers", lambda *_: [server])
    monkeypatch.setattr(flow, "get_oauth_client", lambda *_: oauth)
    assert flow.for_integration(integration, Mock()) is client
    for url in (
        products["gmail"] + "?other=abc",
        products["tasks"],
        "https://example.org",
    ):
        server.server_url = url
        assert flow.for_integration(integration, Mock()) is None
    server.server_url = products["gmail"]
    oauth.provider_mode = IntegrationOAuthProviderMode.MANUAL
    assert flow.for_integration(integration, Mock()) is None
