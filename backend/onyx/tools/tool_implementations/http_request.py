"""The one HTTP sender for the API app tools (REST, GraphQL and preset
tools) and for the GraphQL introspection call of the integration service."""

import time
from email.message import Message
from enum import Enum
from typing import Any
from uuid import UUID

import requests
import urllib3
from pydantic import BaseModel, ConfigDict, JsonValue

from onyx.db.enums import IntegrationKind
from onyx.integrations.call_credentials import (
    credentials_near_expiry,
    mark_credential_rejected,
    resolve_fresh_call_credentials,
)
from onyx.integrations.connections import ConnectionProblem
from onyx.integrations.models import CallCredentials
from onyx.llm.models import ToolResult
from onyx.server.security.models import (
    SSRFProtectionLevel,
    configured_server_ssrf_params,
    outbound_ssrf_params,
)
from onyx.server.security.store import get_security_settings
from onyx.tools.models import CustomToolCallSummary, CustomToolErrorInfo
from onyx.utils.logger import setup_logger
from onyx.utils.url import (
    BodyReadError,
    OutboundSSRFParams,
    SSRFException,
    read_bounded_body,
    ssrf_safe_request,
)
from shared_configs.configs import MULTI_TENANT

logger = setup_logger()

TOOL_REQUEST_TIMEOUT: tuple[float, float] = (10, 120)


def tool_request_ssrf_params(*, member_private: bool = False) -> OutboundSSRFParams:
    """Cloud blocks every internal target. Self-hosted allows private hosts,
    allows loopback only at DISABLED, and always blocks link-local/metadata.

    Self-hosted allows private ranges at every level, VALIDATE_ALL included, so
    admins can call internal APIs. This is an accepted risk (ENG-4421). A
    ``member_private`` integration has no admin behind its URL, so it gets the
    admin SSRF level instead."""
    level = get_security_settings().ssrf_protection_level
    if member_private and not MULTI_TENANT:
        return outbound_ssrf_params(level)
    return configured_server_ssrf_params(
        allow_loopback=not MULTI_TENANT and level == SSRFProtectionLevel.DISABLED
    )


class ToolRequestFailure(str, Enum):
    BLOCKED = "blocked"
    TIMEOUT = "timeout"
    UNREACHABLE = "unreachable"
    REDIRECT = "redirect"


TOOL_REQUEST_FAILURE_MESSAGES: dict[ToolRequestFailure, str] = {
    ToolRequestFailure.BLOCKED: "The destination is not allowed.",
    ToolRequestFailure.TIMEOUT: "The server did not answer in time.",
    ToolRequestFailure.UNREACHABLE: "The connection to the server failed.",
}


class ToolRequestError(Exception):
    """The request did not give a response that the tool can use."""

    def __init__(
        self, failure: ToolRequestFailure, status_code: int | None = None
    ) -> None:
        super().__init__(failure.value)
        self.failure = failure
        self.status_code = status_code

    @property
    def is_unreachable(self) -> bool:
        return self.failure in (
            ToolRequestFailure.TIMEOUT,
            ToolRequestFailure.UNREACHABLE,
        )


class ToolResponse(BaseModel):
    """A response whose body was read up to the limit of the call."""

    model_config = ConfigDict(frozen=True)

    status_code: int
    content_type: str
    body: bytes
    # The body is longer than the limit; ``body`` holds the first part.
    truncated: bool = False

    @property
    def ok(self) -> bool:
        return self.status_code < 400

    @property
    def text(self) -> str:
        """The body decoded with the charset of the response, else UTF-8."""
        header = Message()
        header["Content-Type"] = self.content_type
        try:
            return self.body.decode(
                header.get_content_charset() or "utf-8", errors="replace"
            )
        except LookupError:
            return self.body.decode("utf-8", errors="replace")


def failed_tool_result(
    *,
    tool_name: str,
    integration_id: int,
    message: str,
    status_code: int | None = None,
    is_unreachable: bool = False,
    is_auth_error: bool = False,
    integration_kind: IntegrationKind | None = None,
    response_too_large: bool = False,
) -> ToolResult:
    """The error result of an integration tool call."""
    return ToolResult(
        content=message,
        is_error=True,
        details=CustomToolCallSummary(
            tool_name=tool_name,
            integration_id=integration_id,
            integration_kind=integration_kind,
            response_type="text",
            tool_result=None,
            response_too_large=response_too_large,
            error=CustomToolErrorInfo(
                status_code=status_code,
                message=message,
                is_unreachable=is_unreachable,
                is_auth_error=is_auth_error,
            ),
        ),
    )


def send_tool_request(
    method: str,
    url: str,
    *,
    headers: dict[str, str],
    ssrf: OutboundSSRFParams,
    max_response_bytes: int | None = None,
    json_body: JsonValue | None = None,
    timeout: float | tuple[float, float] = TOOL_REQUEST_TIMEOUT,
    trust_env: bool = True,
    deadline: float | None = None,
) -> ToolResponse:
    """Send one request with the SSRF checks of ``ssrf``. A redirect is
    refused, so a credential header never goes to a second host. The read
    timeout also bounds the whole body read. With ``deadline``, a
    ``time.monotonic()`` value, no wait of the request is longer than the
    time that is left to it, and the body read ends at it. Raises
    ``ToolRequestError``."""
    connect_timeout, read_timeout = (
        timeout if isinstance(timeout, tuple) else (timeout, timeout)
    )
    if deadline is not None:
        left = deadline - time.monotonic()
        if left <= 0:
            raise ToolRequestError(ToolRequestFailure.TIMEOUT)
        connect_timeout = min(connect_timeout, left)
        read_timeout = min(read_timeout, left)
        timeout = (connect_timeout, read_timeout)
    body: dict[str, Any] = {} if json_body is None else {"json": json_body}
    try:
        response = ssrf_safe_request(
            url,
            method=method,
            headers=headers,
            timeout=timeout,
            trust_env=trust_env,
            allow_private_network=ssrf.allow_private_network,
            block_loopback_and_link_local=ssrf.block_loopback_and_link_local,
            block_link_local_only=ssrf.block_link_local_only,
            stream=True,
            **body,
        )
    except (SSRFException, ValueError) as e:
        raise ToolRequestError(ToolRequestFailure.BLOCKED) from e
    except requests.exceptions.Timeout as e:
        raise ToolRequestError(ToolRequestFailure.TIMEOUT) from e
    except requests.exceptions.ConnectionError as e:
        raise ToolRequestError(ToolRequestFailure.UNREACHABLE) from e
    try:
        if response.is_redirect:
            raise ToolRequestError(ToolRequestFailure.REDIRECT, response.status_code)
        bounded = read_bounded_body(
            response,
            max_bytes=max_response_bytes,
            deadline_seconds=read_timeout
            if deadline is None
            else max(0.0, min(read_timeout, deadline - time.monotonic())),
            truncate=True,
        )
        return ToolResponse(
            status_code=response.status_code,
            content_type=response.headers.get("Content-Type", ""),
            body=bounded.content,
            truncated=bounded.truncated,
        )
    except (
        BodyReadError,
        requests.exceptions.Timeout,
        urllib3.exceptions.TimeoutError,
    ) as e:
        raise ToolRequestError(ToolRequestFailure.TIMEOUT) from e
    except (requests.exceptions.RequestException, urllib3.exceptions.HTTPError) as e:
        raise ToolRequestError(ToolRequestFailure.UNREACHABLE) from e
    finally:
        response.close()


def fresh_call_credentials(
    credentials: CallCredentials, acting_user_id: UUID | None, *, rejected: bool
) -> CallCredentials | ConnectionProblem:
    """The credential to send: the given one, or the one resolved again when
    its token expires soon or the server `rejected` it (the user can connect
    again while the run keeps the tool)."""
    if not rejected and not credentials_near_expiry(credentials):
        return credentials
    return resolve_fresh_call_credentials(credentials, acting_user_id)


def note_rejected_credential(
    response: ToolResponse, credentials: CallCredentials
) -> None:
    """A 401 marks the connection of the credential Needs reconnect."""
    if response.status_code != 401:
        return
    try:
        mark_credential_rejected(credentials)
    except Exception:
        logger.exception("Could not record the rejected credential")
