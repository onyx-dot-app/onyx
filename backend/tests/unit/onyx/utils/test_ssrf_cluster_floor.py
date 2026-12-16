"""Link-local, cloud metadata and the in-cluster Kubernetes API are refused at
every SSRF protection level and by every policy, including after a redirect."""

import ipaddress
from collections.abc import Iterator
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from onyx.server.security.models import (
    SSRFProtectionLevel,
    configured_server_ssrf_params,
    outbound_ssrf_params,
    ssrf_error_hint,
)
from onyx.utils import url as url_module
from onyx.utils.url import (
    OutboundSSRFParams,
    SSRFException,
    ssrf_safe_get,
    validate_outbound_http_url,
)

_CLUSTER_API_IP = "10.100.0.1"

_POLICIES = [
    *(outbound_ssrf_params(level) for level in SSRFProtectionLevel),
    configured_server_ssrf_params(allow_loopback=True),
    configured_server_ssrf_params(allow_loopback=False),
    OutboundSSRFParams(
        allow_private_network=True,
        block_loopback_and_link_local=False,
        block_link_local_only=False,
    ),
]

_ALWAYS_BLOCKED_URLS = [
    f"https://{_CLUSTER_API_IP}/api/v1/namespaces",
    f"https://[::ffff:{_CLUSTER_API_IP}]/api",
    "https://kubernetes/api",
    "https://kubernetes.default/api",
    "https://kubernetes.default.svc/api",
    "https://KUBERNETES.default.svc.cluster.local./api",
    "https://kubernetes.default.svc.custom-domain/api",
    "http://169.254.169.254/latest/meta-data/",
    "http://metadata.google.internal./computeMetadata/v1/",
    "http://169.254.10.10/",
    "http://[fe80::1]/",
]


@pytest.fixture(autouse=True)
def cluster_api() -> Iterator[None]:
    with patch(
        "onyx.utils.url.CLUSTER_API_ADDRESSES",
        frozenset({ipaddress.ip_address(_CLUSTER_API_IP)}),
    ):
        yield


@pytest.mark.parametrize("policy", _POLICIES)
@pytest.mark.parametrize("url", _ALWAYS_BLOCKED_URLS)
def test_always_blocked_targets_are_refused_by_every_policy(
    policy: OutboundSSRFParams, url: str
) -> None:
    with pytest.raises(SSRFException):
        validate_outbound_http_url(url, **policy._asdict(), resolve_dns=False)


@pytest.mark.parametrize("policy", _POLICIES)
def test_a_name_that_resolves_to_the_cluster_api_is_refused(
    policy: OutboundSSRFParams,
) -> None:
    with patch(
        "onyx.utils.url.socket.getaddrinfo",
        return_value=[(2, 1, 6, "", (_CLUSTER_API_IP, 443))],
    ):
        with pytest.raises(SSRFException):
            validate_outbound_http_url("https://api.example.test/", **policy._asdict())


def test_ssrf_safe_get_refuses_the_cluster_api_when_loopback_is_allowed() -> None:
    with (
        patch(
            "onyx.utils.url.socket.getaddrinfo",
            return_value=[(2, 1, 6, "", (_CLUSTER_API_IP, 443))],
        ),
        patch("onyx.utils.url._pinned_request") as pinned,
    ):
        with pytest.raises(SSRFException):
            ssrf_safe_get(
                "https://api.example.test/",
                allow_private_network=True,
                block_loopback_and_link_local=False,
                block_link_local_only=True,
            )
    pinned.assert_not_called()


def test_ssrf_safe_get_refuses_a_redirect_to_the_cluster_api() -> None:
    redirect = MagicMock()
    redirect.is_redirect = True
    redirect.headers = {"Location": f"https://{_CLUSTER_API_IP}/api/v1/secrets"}
    calls: list[str] = []

    def fake_pinned(_method: str, url: str, *_args: Any, **_kwargs: Any) -> Any:
        calls.append(url)
        return redirect

    with (
        patch(
            "onyx.utils.url.socket.getaddrinfo",
            return_value=[(2, 1, 6, "", ("93.184.215.14", 443))],
        ),
        patch("onyx.utils.url._pinned_request", side_effect=fake_pinned),
    ):
        with pytest.raises(SSRFException):
            ssrf_safe_get(
                "https://public.example.test/",
                allow_private_network=True,
                block_loopback_and_link_local=False,
                block_link_local_only=True,
            )
    assert calls == ["https://public.example.test/"]


@pytest.mark.parametrize(
    "url", ["https://kubernetes.default.svc/api", f"https://{_CLUSTER_API_IP}/"]
)
def test_the_hint_says_the_cluster_api_is_never_allowed(url: str) -> None:
    with patch(
        "onyx.server.security.models.CLUSTER_API_ADDRESSES",
        frozenset({ipaddress.ip_address(_CLUSTER_API_IP)}),
    ):
        assert "never permitted" in ssrf_error_hint(url, SSRFException("blocked"))


def test_cluster_api_addresses_come_from_the_pod_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("KUBERNETES_SERVICE_HOST", _CLUSTER_API_IP)
    monkeypatch.setenv("KUBERNETES_PORT_443_TCP_ADDR", "fd00::1")
    assert url_module._load_cluster_api_addresses() == frozenset(
        {ipaddress.ip_address(_CLUSTER_API_IP), ipaddress.ip_address("fd00::1")}
    )
