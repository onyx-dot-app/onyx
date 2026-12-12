"""The playground's limits, one case each, shared by the playground-on and
playground-off tests. A case fills a tenant's allowance, then tries one more.
To cover a new limit, add a case to ``LIMIT_CASES``."""

import json
from collections.abc import Callable
from uuid import uuid4

import httpx
import httpx2
from pydantic import BaseModel, ConfigDict

from onyx.configs.constants import DocumentSource
from onyx.db.enums import UsageType
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.server.query_and_chat.models import (
    AUTO_PLACE_AFTER_LATEST_MESSAGE,
    SendMessageRequest,
)
from tests.integration.common_utils.constants import API_SERVER_URL
from tests.integration.common_utils.http_client import client
from tests.integration.common_utils.managers.cc_pair import CCPairManager
from tests.integration.common_utils.managers.chat import ChatSessionManager
from tests.integration.common_utils.managers.connector import ConnectorManager
from tests.integration.common_utils.managers.file import FileManager
from tests.integration.common_utils.managers.integration import IntegrationManager
from tests.integration.common_utils.test_models import DATestUser

_MEGABYTE = 1024 * 1024


class LimitAttempt(BaseModel):
    """The answer to one more of a limited thing: from an HTTP response, or
    from a chat stream's error packet."""

    status_code: int
    error_code: str | None = None
    limit_type: str | None = None

    @property
    def refused(self) -> bool:
        return self.error_code == OnyxErrorCode.RATE_LIMITED.code

    @property
    def allowed(self) -> bool:
        """It went through: a success status and no error, from any limit or
        for any other reason."""
        return 200 <= self.status_code < 300 and self.error_code is None

    @classmethod
    def from_response(
        cls, response: httpx.Response | httpx2.Response
    ) -> "LimitAttempt":
        if response.is_success:
            return cls(status_code=response.status_code)
        body = response.json()
        return cls(
            status_code=response.status_code,
            error_code=body.get("error_code"),
            limit_type=body.get("limit_type"),
        )


class LimitCase(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    usage_type: UsageType
    # What the control plane sends for the tenant.
    override: int
    # Uses the allowance up to ``override``.
    fill: Callable[[DATestUser], None]
    # Tries one more.
    attempt: Callable[[DATestUser], LimitAttempt]
    # Off the playground the attempt chats through the tenant's provisioned
    # OpenAI provider, which has no usable key in CI, so that test skips it.
    calls_llm: bool = False


def nothing(_: DATestUser) -> None:
    """For a case whose override is the whole allowance already used."""


def create_file_connector(user: DATestUser) -> None:
    CCPairManager.create_from_scratch(
        source=DocumentSource.FILE, user_performing_action=user
    )


def try_create_file_connector(user: DATestUser) -> LimitAttempt:
    return LimitAttempt.from_response(
        ConnectorManager.create_raw(
            user_performing_action=user, name=f"limit-{uuid4().hex[:8]}"
        )
    )


def _custom_api_body() -> dict[str, object]:
    spec = {
        "openapi": "3.0.0",
        "info": {"title": "Weather", "version": "1.0"},
        "servers": [{"url": "https://weather.example.com"}],
        "paths": {
            "/forecast": {
                "get": {"operationId": "get_forecast", "summary": "Get the forecast"}
            }
        },
    }
    return {
        "name": f"limit-{uuid4().hex[:8]}",
        "for_organization": True,
        "auth_mode": "none",
        "config": {"shape": "openapi", "openapi_document": json.dumps(spec)},
    }


def create_custom_api(user: DATestUser) -> None:
    IntegrationManager.create(_custom_api_body(), user)


def try_create_custom_api(user: DATestUser) -> LimitAttempt:
    return LimitAttempt.from_response(
        IntegrationManager.create_raw(_custom_api_body(), user)
    )


def try_upload_2mb_file(user: DATestUser) -> LimitAttempt:
    return LimitAttempt.from_response(
        FileManager.upload_connector_files(
            [("limit.txt", b"x" * (2 * _MEGABYTE))], user, "text/plain"
        )
    )


def try_send_message(user: DATestUser) -> LimitAttempt:
    """A refusal before the turn starts is an HTTP error; one after it is the
    stream's error packet."""
    chat_session = ChatSessionManager.create(user_performing_action=user)
    request = SendMessageRequest(
        message="Hello",
        chat_session_id=chat_session.id,
        parent_message_id=AUTO_PLACE_AFTER_LATEST_MESSAGE,
    )
    with client.stream(
        "POST",
        f"{API_SERVER_URL}/chat/send-chat-message",
        json=request.model_dump(mode="json"),
        headers=user.headers,
        cookies=user.cookies,
    ) as response:
        if not response.is_success:
            response.read()
            return LimitAttempt.from_response(response)
        error = ChatSessionManager.analyze_response(response).error
    if error is None:
        return LimitAttempt(status_code=response.status_code)
    return LimitAttempt(
        status_code=response.status_code,
        error_code=error.error_code,
        limit_type=error.details.get("limit_type"),
    )


LIMIT_CASES = [
    LimitCase(
        usage_type=UsageType.CONNECTORS,
        override=1,
        fill=create_file_connector,
        attempt=try_create_file_connector,
    ),
    LimitCase(
        usage_type=UsageType.CUSTOM_APIS,
        override=1,
        fill=create_custom_api,
        attempt=try_create_custom_api,
    ),
    LimitCase(
        usage_type=UsageType.STORAGE_BYTES,
        override=_MEGABYTE,
        fill=nothing,
        attempt=try_upload_2mb_file,
    ),
    LimitCase(
        usage_type=UsageType.MESSAGES,
        override=0,
        fill=nothing,
        attempt=try_send_message,
        calls_llm=True,
    ),
]
