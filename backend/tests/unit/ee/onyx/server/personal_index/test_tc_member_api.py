from unittest.mock import MagicMock, patch

import pytest

from ee.onyx.server.personal_index import api
from ee.onyx.server.personal_index.models import (
    ConnectTemplateRequest,
    ConnectTemplateResponse,
)
from onyx.db.enums import Permission


@pytest.mark.parametrize("allowed", [True, False])
def test_connect_passes_the_token_scope_cap(allowed: bool) -> None:
    http_request = MagicMock()
    with (
        patch.object(api, "ensure_personal_index_enabled"),
        patch.object(api, "token_allows", return_value=allowed) as token_allows,
        patch.object(
            api,
            "connect_template",
            return_value=ConnectTemplateResponse(
                state="sign_in_required", authorization_url="https://sign.in"
            ),
        ) as connect,
    ):
        api.connect_member_template(
            http_request,
            7,
            ConnectTemplateRequest(),
            user=MagicMock(),
            db_session=MagicMock(),
        )
    token_allows.assert_called_once_with(http_request, Permission.MANAGE_ACTIONS)
    assert connect.call_args.kwargs["token_may_manage"] is allowed
