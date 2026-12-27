"""The playground's onboarding asks the control plane which company is behind
the creator's email. A missing or failed answer means "ask for the industry"."""

from collections.abc import Callable
from typing import Any
from unittest.mock import patch

import httpx
import pytest

from ee.onyx.server.tenants.provisioning import fetch_company_info
from onyx.server.features.playground_onboarding.models import CompanyInfo

_MODULE = "ee.onyx.server.tenants.provisioning"
EMAIL = "sam@acme.com"


def _post_answering(
    handler: Callable[[httpx.Request], httpx.Response],
) -> Callable[..., httpx.Response]:
    """`httpx.post` routed to `handler` instead of the network."""

    def post(url: str, **kwargs: Any) -> httpx.Response:
        kwargs.pop("timeout", None)
        with httpx.Client(transport=httpx.MockTransport(handler)) as client:
            return client.post(url, **kwargs)

    return post


def _unreachable(request: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError("refused", request=request)


def test_returns_the_company() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            200,
            json={
                "found": True,
                "company_name": "acme",
                "industry": "computer software",
                "employee_count": 120,
                "size": "51-200",
            },
        )

    with (
        patch(f"{_MODULE}.httpx.post", _post_answering(handler)),
        patch(f"{_MODULE}.generate_data_plane_token", return_value="token"),
    ):
        company = fetch_company_info(EMAIL)

    assert company == CompanyInfo(
        company_name="acme",
        industry="computer software",
        employee_count=120,
        size="51-200",
    )
    assert seen[0].url.path.endswith("/company-info")
    assert seen[0].headers["Authorization"] == "Bearer token"


@pytest.mark.parametrize(
    "handler",
    [
        lambda _request: httpx.Response(200, json={"found": False}),
        lambda _request: httpx.Response(404, text="no route"),
        lambda _request: httpx.Response(200, text="not json"),
        _unreachable,
    ],
    ids=["not-found", "old-control-plane", "bad-answer", "unreachable"],
)
def test_no_company_when_the_answer_is_missing(
    handler: Callable[[httpx.Request], httpx.Response],
) -> None:
    with (
        patch(f"{_MODULE}.httpx.post", _post_answering(handler)),
        patch(f"{_MODULE}.generate_data_plane_token", return_value="token"),
    ):
        assert fetch_company_info(EMAIL) is None
