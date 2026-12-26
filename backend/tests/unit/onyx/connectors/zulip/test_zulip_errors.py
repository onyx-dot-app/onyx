import pytest

from onyx.connectors.zulip.utils import ZulipAPIError, call_api


def test_api_error_keeps_message_with_code() -> None:
    error = ZulipAPIError(code="UNAUTHORIZED", msg="Invalid API key")
    assert (
        str(error) == "Error occurred during Zulip API call: Invalid API key"
        " (UNAUTHORIZED)"
    )


def test_api_error_without_code() -> None:
    error = ZulipAPIError(msg="Invalid API key")
    assert str(error) == "Error occurred during Zulip API call: Invalid API key"


def test_call_api_error_names_message_and_code() -> None:
    def fun() -> dict[str, str]:
        return {"result": "error", "code": "BAD_REQUEST", "msg": "Invalid anchor"}

    with pytest.raises(ZulipAPIError) as excinfo:
        call_api(fun)
    assert str(excinfo.value) == (
        "Error occurred during Zulip API call: Invalid anchor (BAD_REQUEST)"
    )
