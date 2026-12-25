"""``POST /auth/verify`` needs the account password next to the emailed token."""

from collections.abc import Generator
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from fastapi_users.exceptions import InvalidVerifyToken

from onyx.auth.users import get_user_manager
from onyx.error_handling.exceptions import register_onyx_exception_handlers
from onyx.server.auth.verify_email_api import router


@pytest.fixture
def manager() -> AsyncMock:
    return AsyncMock()


@pytest.fixture
def client(manager: AsyncMock) -> Generator[TestClient, None, None]:
    app = FastAPI()
    register_onyx_exception_handlers(app)
    app.include_router(router, prefix="/auth")
    app.dependency_overrides[get_user_manager] = lambda: manager
    with TestClient(app) as test_client:
        yield test_client


def test_token_alone_is_refused(client: TestClient, manager: AsyncMock) -> None:
    response = client.post("/auth/verify", json={"token": "emailed"})

    assert response.status_code == 422
    manager.verify.assert_not_awaited()


def test_bad_token(client: TestClient, manager: AsyncMock) -> None:
    manager.verify.side_effect = InvalidVerifyToken()

    response = client.post("/auth/verify", json={"token": "t", "password": "p"})

    assert response.status_code == 400
    assert response.json()["detail"] == "VERIFY_USER_BAD_TOKEN"
