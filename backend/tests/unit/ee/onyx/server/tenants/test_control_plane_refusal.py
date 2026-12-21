"""A control-plane refusal reaches the admin with its status and message."""

import asyncio
from unittest.mock import MagicMock, patch

import pytest

from ee.onyx.server.tenants import billing, billing_api
from onyx.error_handling.exceptions import OnyxError

_SALES = "Onyx plans are no longer sold by card. Contact sales."


def _refusal(status_code: int, body: object) -> MagicMock:
    response = MagicMock()
    response.ok = False
    response.status_code = status_code
    response.json.return_value = body
    response.request.path_url = "/create-checkout-session"
    return response


@pytest.mark.parametrize("status_code", [403, 409, 410, 503])
def test_checkout_refusal_keeps_status_and_detail(status_code: int) -> None:
    with (
        patch.object(billing, "generate_data_plane_token", return_value="t"),
        patch.object(
            billing.requests,
            "post",
            return_value=_refusal(status_code, {"detail": _SALES}),
        ),
        pytest.raises(OnyxError) as raised,
    ):
        billing.fetch_stripe_checkout_session("tenant_a")

    assert raised.value.status_code == status_code
    assert raised.value.detail == _SALES


def test_portal_refusal_keeps_status_and_detail() -> None:
    with (
        patch.object(billing, "generate_data_plane_token", return_value="t"),
        patch.object(
            billing.requests, "post", return_value=_refusal(403, {"detail": _SALES})
        ),
        pytest.raises(OnyxError) as raised,
    ):
        billing.fetch_customer_portal_session("tenant_a")

    assert raised.value.status_code == 403
    assert raised.value.detail == _SALES


def test_refusal_without_a_json_body_still_keeps_the_status() -> None:
    response = _refusal(503, None)
    response.json.side_effect = ValueError("not json")
    with (
        patch.object(billing, "generate_data_plane_token", return_value="t"),
        patch.object(billing.requests, "post", return_value=response),
        pytest.raises(OnyxError) as raised,
    ):
        billing.fetch_stripe_checkout_session("tenant_a")

    assert raised.value.status_code == 503
    assert "503" in raised.value.detail


def test_subscription_session_route_passes_the_refusal_on() -> None:
    with (
        patch.object(billing_api, "CURRENT_TENANT_ID_CONTEXTVAR") as tenant,
        patch.object(billing, "generate_data_plane_token", return_value="t"),
        patch.object(
            billing.requests, "post", return_value=_refusal(403, {"detail": _SALES})
        ),
        pytest.raises(OnyxError) as raised,
    ):
        tenant.get.return_value = "tenant_a"
        asyncio.run(billing_api.create_subscription_session(None, MagicMock()))

    assert raised.value.status_code == 403
    assert raised.value.detail == _SALES
