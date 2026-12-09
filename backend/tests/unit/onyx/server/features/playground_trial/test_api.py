from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from pydantic import ValidationError

from onyx.db.models import User
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.server.features.playground_trial import api
from onyx.server.features.playground_trial.api import TalkToSalesRequest
from onyx.server.features.playground_trial.lead import SalesLeadKind

ADMIN = User(id=uuid4(), email="sam@acme.com", is_active=True)


@pytest.fixture
def send(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    """A deployment with the sales email set up; returns the sender."""
    sender = MagicMock()
    monkeypatch.setattr(api, "SALES_EMAIL_ENABLED", True)
    monkeypatch.setattr(api, "get_current_tenant_id", lambda: "tenant_abc")
    monkeypatch.setattr(api, "send_sales_lead", sender)
    return sender


@pytest.fixture
def build(monkeypatch: pytest.MonkeyPatch, send: MagicMock) -> MagicMock:  # noqa: ARG001
    """The lead builder, with the sender stubbed."""
    builder = MagicMock()
    monkeypatch.setattr(api, "build_sales_lead", builder)
    return builder


def _talk(request: TalkToSalesRequest) -> int:
    return api.talk_to_sales(request, ADMIN, MagicMock()).status_code


def test_sends_the_lead(build: MagicMock, send: MagicMock) -> None:
    status = _talk(
        TalkToSalesRequest(kind=SalesLeadKind.EMAIL, message="  Hi  ", source="corner")
    )

    assert status == 204
    kwargs = build.call_args.kwargs
    assert (kwargs["user"], kwargs["kind"], kwargs["message"], kwargs["source"]) == (
        ADMIN,
        SalesLeadKind.EMAIL,
        "Hi",
        "corner",
    )
    send.assert_called_once_with(build.return_value)


def test_a_blank_message_is_none(build: MagicMock) -> None:
    _talk(TalkToSalesRequest(kind=SalesLeadKind.CALL, message="   "))

    assert build.call_args.kwargs["message"] is None


def test_refused_when_sales_email_is_not_set_up(
    build: MagicMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(api, "SALES_EMAIL_ENABLED", False)

    with pytest.raises(OnyxError) as refused:
        _talk(TalkToSalesRequest(kind=SalesLeadKind.EMAIL))

    assert refused.value.error_code is OnyxErrorCode.FEATURE_DISABLED
    build.assert_not_called()


@pytest.mark.parametrize(
    "fields",
    [
        {"kind": "email", "message": "x" * 2001},
        {"kind": "email", "source": "Caps Notice"},
        {"kind": "fax"},
    ],
)
def test_rejects_a_bad_request(fields: dict[str, str]) -> None:
    with pytest.raises(ValidationError):
        TalkToSalesRequest.model_validate(fields)
