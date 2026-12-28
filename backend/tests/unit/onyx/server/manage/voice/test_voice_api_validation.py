"""A voice provider target URI follows the provider base URL policy: on
self-hosted deployments private and loopback servers are allowed and cloud
metadata is refused; on multi-tenant deployments every internal target is
refused, whatever the provider type."""

import pytest

from onyx.error_handling.exceptions import OnyxError
from onyx.server.security import models as security_models
from onyx.server.security.models import validate_provider_base_url


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1:5000",
        "http://localhost:11434",
        "http://10.0.0.5:5000",
        "https://8.8.8.8/speech",
    ],
)
def test_self_hosted_allows_loopback_and_private_targets(
    monkeypatch: pytest.MonkeyPatch, url: str
) -> None:
    monkeypatch.setattr(security_models, "MULTI_TENANT", False)
    assert validate_provider_base_url(url, field="target URI") == url


@pytest.mark.parametrize(
    "url", ["http://169.254.169.254/latest/", "http://metadata.google.internal/"]
)
def test_self_hosted_refuses_cloud_metadata(
    monkeypatch: pytest.MonkeyPatch, url: str
) -> None:
    monkeypatch.setattr(security_models, "MULTI_TENANT", False)
    with pytest.raises(OnyxError, match="Invalid target URI"):
        validate_provider_base_url(url, field="target URI")


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1:5000",
        "http://localhost:11434",
        "http://10.0.0.5:5000",
        "http://169.254.169.254/latest/",
    ],
)
def test_multi_tenant_refuses_internal_targets(
    monkeypatch: pytest.MonkeyPatch, url: str
) -> None:
    monkeypatch.setattr(security_models, "MULTI_TENANT", True)
    with pytest.raises(OnyxError, match="Invalid target URI") as exc_info:
        validate_provider_base_url(url, field="target URI")
    assert exc_info.value.status_code == 400


def test_multi_tenant_allows_a_public_target(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(security_models, "MULTI_TENANT", True)
    url = "https://8.8.8.8/speech"
    assert validate_provider_base_url(url, field="target URI") == url


def test_no_target_is_left_unset() -> None:
    assert validate_provider_base_url(None, field="target URI") is None
