from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
from fastapi_users import exceptions
from fastapi_users.jwt import generate_jwt

from onyx.auth import users
from shared_configs.contextvars import CURRENT_TENANT_ID_CONTEXTVAR


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "tenant_id",
    [
        None,
        "public",
        "tenant_template",
        "invalid",
        "tenant_aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
    ],
)
async def test_reset_rejects_missing_or_invalid_workspace(
    tenant_id: str | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(users, "MULTI_TENANT", True)
    manager = users.UserManager(MagicMock())
    manager.reset_password_token_secret = uuid4().hex
    claims = {
        "aud": manager.reset_password_token_audience,
        "sub": str(uuid4()),
        "password_fgpt": "unused",
    }
    if tenant_id is not None:
        claims["tenant_id"] = tenant_id
    token = generate_jwt(claims, manager.reset_password_token_secret, 60)
    other = f"tenant_{uuid4()}"
    context = CURRENT_TENANT_ID_CONTEXTVAR.set(other)
    try:
        with (
            patch("onyx.auth.users.tenant_schema_exists", return_value=False),
            pytest.raises(exceptions.InvalidResetPasswordToken),
        ):
            await manager.reset_password(token, "unused")
        assert CURRENT_TENANT_ID_CONTEXTVAR.get() == other
    finally:
        CURRENT_TENANT_ID_CONTEXTVAR.reset(context)
