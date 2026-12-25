import abc
import copy
import json
import uuid
from collections.abc import Callable, Mapping
from io import BytesIO
from typing import Any, List
from urllib.parse import urlsplit
from uuid import UUID

from pydantic import JsonValue, TypeAdapter
from typing_extensions import override

from onyx.agents.tools import ToolInvocation
from onyx.configs.constants import FileOrigin
from onyx.file_store.file_store import get_default_file_store
from onyx.integrations.connections import ConnectionProblem
from onyx.integrations.models import INTEGRATION_ENTRY_ID_PREFIX, CallCredentials
from onyx.llm.models import ToolDefinition, ToolResult
from onyx.server.features.mcp.models import merge_mcp_headers
from onyx.tools.interface import Tool
from onyx.tools.models import (
    CHAT_SESSION_ID_PLACEHOLDER,
    MESSAGE_ID_PLACEHOLDER,
    USER_EMAIL_PLACEHOLDER,
    USER_ID_PLACEHOLDER,
    CodeModeExposure,
    CodeModeFunctionName,
    ConnectorAuthFailure,
    CustomToolCallSummary,
    CustomToolErrorInfo,
    CustomToolUserFileSnapshot,
    DynamicSchemaInfo,
    IntegrationActionRef,
    ToolApprovalScope,
    ToolCallException,
    ToolContext,
)
from onyx.tools.ordering import ToolRank
from onyx.tools.tool_implementations.api_app.openapi_parsing import (
    REQUEST_BODY,
    MethodSpec,
    openapi_operations,
    openapi_to_method_specs,
    openapi_to_url,
)
from onyx.tools.tool_implementations.connectors.connect_card import (
    with_connector_auth_note,
)
from onyx.tools.tool_implementations.http_request import (
    TOOL_REQUEST_FAILURE_MESSAGES,
    ToolRequestError,
    ToolRequestFailure,
    failed_tool_result,
    fresh_call_credentials,
    note_rejected_credential,
    send_tool_request,
    tool_request_ssrf_params,
)
from onyx.tools.tool_name import model_tool_name
from onyx.utils.logger import setup_logger
from onyx.utils.url import validate_outbound_http_url

logger = setup_logger()


def validate_api_app_url(
    url: str, *, resolve_dns: bool = True, member_private: bool = False
) -> None:
    """Raises ``SSRFException`` or ``ValueError`` for a blocked destination."""
    params = tool_request_ssrf_params(member_private=member_private)
    validate_outbound_http_url(
        url,
        allow_private_network=params.allow_private_network,
        block_loopback_and_link_local=params.block_loopback_and_link_local,
        block_link_local_only=params.block_link_local_only,
        resolve_dns=resolve_dns,
    )


_OPERATION_POSITION_KEY = "x-onyx-operation-position"

_FAILURE_MESSAGES: dict[ToolRequestFailure, str] = {
    **TOOL_REQUEST_FAILURE_MESSAGES,
    ToolRequestFailure.REDIRECT: (
        "The {name} tool failed because the server sent a redirect. An admin "
        "must set the plugin's server URL to the final location."
    ),
}


class ApiTool(Tool):
    """A chat tool that sends one HTTP request to an API app, with the
    credential merged over ``headers``."""

    counts_as_action_call = True

    rank = ToolRank.INTEGRATION

    def __init__(
        self,
        *,
        integration_id: int,
        action_id: int,
        action_key: str,
        name_parts: tuple[str, str],
        display_name: str,
        description: str,
        parameters: dict[str, JsonValue],
        base_url: str,
        headers: dict[str, str],
        approval: ToolApprovalScope | None,
        credentials: CallCredentials,
        acting_user_id: UUID | None = None,
        member_private: bool = False,
        namespace_description: str | None = None,
    ) -> None:
        self.approval = approval
        self._member_private = member_private
        self._integration_id = integration_id
        self._integration_name = name_parts[0]
        self._namespace_description = namespace_description
        self._action_key = action_key
        self.integration_action = IntegrationActionRef(
            integration_id=integration_id, action_id=action_id, key=action_key
        )
        self.model_name_source = (*name_parts, f"action:{action_id}")
        self._name = model_tool_name(*name_parts)
        self._display_name = display_name
        self._description = description
        self._parameters = parameters
        self._extra_headers = headers
        self._credentials = credentials
        # The server rejected the credential: the next call reads the user's
        # sign-in again.
        self._rejected = False
        self._acting_user_id = acting_user_id
        self._base_url = base_url

    @override
    def credentials_changed(self) -> None:
        self._rejected = True

    @property
    def headers(self) -> dict[str, str]:
        """The credential wins over a request header of the same name."""
        return merge_mcp_headers(self._extra_headers, self._credentials.headers)

    @abc.abstractmethod
    def _request(self, arguments: dict[str, JsonValue]) -> tuple[str, str, JsonValue]:
        """The method, URL and JSON body of one call."""

    @property
    def id(self) -> int | None:
        return None

    code_mode_exposure = CodeModeExposure.DEFERRED

    @property
    def code_mode_function_name(self) -> CodeModeFunctionName:
        # A program calls the tool by its model name. The namespace groups
        # the tools of one app, as an MCP server's.
        return CodeModeFunctionName(
            name=self._action_key,
            namespace=model_tool_name(self._integration_name, "").removesuffix("__"),
            namespace_description=self._namespace_description,
            qualified_name=self._name,
            namespace_server_id=f"{INTEGRATION_ENTRY_ID_PREFIX}{self._integration_id}",
        )

    @property
    def name(self) -> str:
        return self._name

    @property
    def description(self) -> str:
        return self._description

    @property
    def display_name(self) -> str:
        return self._display_name

    def tool_definition(self) -> ToolDefinition:
        return ToolDefinition(
            name=self._name, description=self._description, parameters=self._parameters
        )

    def rename(self, name: str) -> None:
        self._name = name

    def _save_and_get_file_references(
        self, file_content: bytes | str, content_type: str
    ) -> List[str]:
        file_store = get_default_file_store()

        file_id = str(uuid.uuid4())

        if isinstance(file_content, str):
            content = BytesIO(file_content.encode())
        else:
            content = BytesIO(file_content)

        file_store.save_file(
            file_id=file_id,
            content=content,
            display_name=file_id,
            file_origin=FileOrigin.CHAT_UPLOAD,
            file_type=content_type,
            file_metadata={
                "content_type": content_type,
            },
        )

        return [file_id]

    def _failed_response(
        self,
        status_code: int | None,
        message: str,
        is_unreachable: bool = False,
        is_auth_error: bool = False,
    ) -> ToolResult:
        return failed_tool_result(
            tool_name=self._name,
            integration_id=self._integration_id,
            message=message,
            status_code=status_code,
            is_unreachable=is_unreachable,
            is_auth_error=is_auth_error,
        )

    def _run(self, invocation: ToolInvocation, context: ToolContext) -> ToolResult:
        method, url, request_body = self._request(invocation.arguments)
        credentials = fresh_call_credentials(
            self._credentials, self._acting_user_id, rejected=self._rejected
        )
        auth = ConnectorAuthFailure(
            integration_id=self._integration_id,
            integration_name=self._integration_name,
            connection_id=self._credentials.connection_id,
        )
        if isinstance(credentials, ConnectionProblem):
            return with_connector_auth_note(
                self._failed_response(
                    status_code=None,
                    message=f"{self._name} cannot authenticate: {credentials.reason}",
                    is_auth_error=True,
                ),
                context,
                auth,
            )
        self._credentials = credentials
        try:
            response = send_tool_request(
                method,
                url,
                headers=self.headers,
                ssrf=tool_request_ssrf_params(member_private=self._member_private),
                json_body=request_body,
            )
        except ToolRequestError as e:
            logger.warning(
                "%s request failed: %s", self._name, e.failure.value, exc_info=True
            )
            return self._failed_response(
                status_code=e.status_code,
                message=_FAILURE_MESSAGES[e.failure].format(name=self._name),
                is_unreachable=e.is_unreachable,
            )
        note_rejected_credential(response, credentials)
        self._rejected = response.status_code == 401
        content_type = response.content_type

        # Detect HTTP errors — only 401/403 are flagged as auth errors
        error_info: CustomToolErrorInfo | None = None
        if response.status_code in (401, 403):
            error_info = CustomToolErrorInfo(
                is_auth_error=True,
                status_code=response.status_code,
                message=f"{self._name} action failed because of authentication error",
            )
            logger.warning(
                "Auth error from REST tool '%s': HTTP %s",
                self._name,
                response.status_code,
            )

        tool_result: CustomToolUserFileSnapshot | JsonValue
        response_type: str

        if "text/csv" in content_type:
            file_ids = self._save_and_get_file_references(response.body, content_type)
            tool_result = CustomToolUserFileSnapshot(file_ids=file_ids)
            response_type = "csv"

        elif "image/" in content_type:
            file_ids = self._save_and_get_file_references(response.body, content_type)
            tool_result = CustomToolUserFileSnapshot(file_ids=file_ids)
            response_type = "image"

        else:
            try:
                tool_result = json.loads(response.body)
                response_type = "json"
            except ValueError:
                logger.exception(
                    "Failed to parse response as JSON for tool '%s'", self._name
                )
                tool_result = response.text
                response_type = "text"

        logger.info(
            "Returning tool response for %s with type %s", self._name, response_type
        )

        content = (
            TypeAdapter(CustomToolUserFileSnapshot | JsonValue)
            .dump_json(tool_result)
            .decode()
        )

        result = ToolResult(
            details=CustomToolCallSummary(
                tool_name=self._name,
                integration_id=self._integration_id,
                response_type=response_type,
                tool_result=tool_result,
                error=error_info,
                status_code=response.status_code,
            ),
            content=content,
            is_error=not response.ok or self._failed(tool_result),
        )
        return (
            with_connector_auth_note(result, context, auth)
            if error_info is not None
            else result
        )

    def _failed(self, tool_result: CustomToolUserFileSnapshot | JsonValue) -> bool:  # noqa: ARG002
        """Whether a response with a success status reports a failure."""
        return False


class RestTool(ApiTool):
    """One operation of an OpenAPI integration."""

    def __init__(
        self,
        integration_id: int,
        integration_name: str,
        method_spec: MethodSpec,
        base_url: str,
        headers: dict[str, str],
        approval: ToolApprovalScope | None,
        action_id: int,
        # The operationId before placeholder substitution.
        action_key: str,
        credentials: CallCredentials,
        acting_user_id: UUID | None = None,
        member_private: bool = False,
        namespace_description: str | None = None,
    ) -> None:
        super().__init__(
            integration_id=integration_id,
            action_id=action_id,
            action_key=action_key,
            name_parts=(integration_name, action_key),
            display_name=method_spec.display_name,
            description=method_spec.summary,
            parameters=method_spec.to_tool_definition().parameters,
            base_url=base_url,
            headers=headers,
            approval=approval,
            credentials=credentials,
            acting_user_id=acting_user_id,
            member_private=member_private,
            namespace_description=namespace_description,
        )
        self._method_spec = method_spec

    def _request(self, arguments: dict[str, JsonValue]) -> tuple[str, str, JsonValue]:
        path_params = {}
        for path_param_schema in self._method_spec.get_path_param_schemas():
            param_name = path_param_schema["name"]
            if param_name not in arguments:
                raise ToolCallException(
                    message=f"Missing required path parameter '{param_name}' in {self._name} tool call",
                    llm_facing_message=(
                        f"The {self._name} tool requires the '{param_name}' path parameter. "
                        f"Please provide it in the tool call arguments."
                    ),
                )
            path_params[param_name] = arguments[param_name]

        query_params = {}
        for query_param_schema in self._method_spec.get_query_param_schemas():
            name = query_param_schema["name"]
            if name not in arguments:
                continue
            value = arguments[name]
            # Form serialization omits an empty array. A required parameter
            # must not silently disappear from the outbound request.
            if (
                query_param_schema.get("required")
                and query_param_schema.get("style", "form") == "form"
                and isinstance(value, list)
                and not value
            ):
                raise ToolCallException(
                    message=f"Empty required query array '{name}' in {self._name} tool call",
                    llm_facing_message=(
                        f"The '{name}' query parameter requires at least one value. "
                        "Please provide a non-empty array."
                    ),
                )
            query_params[name] = value

        url = self._method_spec.build_url(self._base_url, path_params, query_params)
        # The client removes these segments, so the request, with its
        # credential, would go to a path outside the server URL.
        if any(segment in (".", "..") for segment in urlsplit(url).path.split("/")):
            raise ToolCallException(
                message=f"A path parameter of {self._name} is '.' or '..'",
                llm_facing_message=(
                    f"The {self._name} tool does not accept '.' or '..' as a "
                    "path parameter."
                ),
            )
        return self._method_spec.method, url, arguments.get(REQUEST_BODY)


def build_rest_tools(
    integration_id: int,
    action_ids: Mapping[str, int],
    integration_name: str,
    openapi_schema: dict[str, Any],
    dynamic_schema_info: DynamicSchemaInfo,
    headers: dict[str, str],
    credentials: CallCredentials,
    approval_for: Callable[[int], ToolApprovalScope | None] | None = None,
    acting_user_id: UUID | None = None,
    member_private: bool = False,
    namespace_description: str | None = None,
) -> list[RestTool]:
    """Build RestTool instances from an OpenAPI schema.

    Placeholder substitution: the JSON-serialized schema is scanned for the following literal strings and
    each is replaced with the corresponding per-request value before the tool
    is built:

      - ``CHAT_SESSION_ID``  -> current chat session UUID
      - ``MESSAGE_ID``       -> current chat message id
      - ``USER_ID``          -> current user UUID (skipped for anonymous users)
      - ``USER_EMAIL``       -> current user email (skipped for anonymous users)

    Placeholders whose value is ``None`` (e.g. an anonymous user's identity)
    are left untouched in the schema rather than substituted with an empty
    string. Substitution only happens inside the OpenAPI schema; static
    ``headers`` are not templated. ``approval_for`` gets the
    operationId from before the substitution. Only the operations in
    ``action_ids`` (operationId to stored action id) give a tool.
    """
    # Mark each operation with its position, so that it keeps its own action
    # key when two paths render to the same path.
    action_keys: list[str] = []
    marked_schema = copy.deepcopy(openapi_schema)
    for _, _, _, operation in openapi_operations(marked_schema):
        operation[_OPERATION_POSITION_KEY] = len(action_keys)
        action_keys.append(str(operation.get("operationId") or ""))
    schema_str = json.dumps(marked_schema)
    placeholders = {
        CHAT_SESSION_ID_PLACEHOLDER: dynamic_schema_info.chat_session_id,
        MESSAGE_ID_PLACEHOLDER: dynamic_schema_info.message_id,
        USER_ID_PLACEHOLDER: dynamic_schema_info.user_id,
        USER_EMAIL_PLACEHOLDER: dynamic_schema_info.user_email,
    }
    for placeholder, value in placeholders.items():
        if value:
            schema_str = schema_str.replace(placeholder, str(value))
    openapi_schema = json.loads(schema_str)

    url = openapi_to_url(openapi_schema)
    method_specs = openapi_to_method_specs(openapi_schema)

    tools = []
    for method_spec in method_specs:
        action_key = action_keys[method_spec.spec.pop(_OPERATION_POSITION_KEY)]
        if action_key not in action_ids:
            continue
        tools.append(
            RestTool(
                integration_id=integration_id,
                integration_name=integration_name,
                method_spec=method_spec,
                base_url=url,
                headers=headers,
                approval=(
                    approval_for(action_ids[action_key]) if approval_for else None
                ),
                action_id=action_ids[action_key],
                action_key=action_key,
                credentials=credentials,
                acting_user_id=acting_user_id,
                member_private=member_private,
                namespace_description=namespace_description,
            )
        )
    return tools
