"""What a user adds to a chat from an MCP server: resources, resource
templates and prompts, read with the user's own credentials.

A user reaches a server here when a chat of the agent could call its tools:
the same access, sign-in and SSRF checks as a tool call. The server's content
reaches the model as user content, never as instructions."""

import posixpath
from collections.abc import Callable
from urllib.parse import urlparse

from mcp.client.auth import OAuthClientProvider
from mcp.types import (
    AudioContent,
    BlobResourceContents,
    EmbeddedResource,
    ImageContent,
    PromptReference,
    ResourceLink,
    ResourceTemplateReference,
    TextContent,
    TextResourceContents,
)
from sqlalchemy.orm import Session
from uritemplate import URITemplate
from uritemplate.variable import Operator, VariableValueDict

from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import IntegrationAuthMode, MCPTransport
from onyx.db.integration import get_integration_by_id, get_mcp_server_for_integration
from onyx.db.models import Integration, User
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.file_store.serving import ensure_filename_extension
from onyx.integrations.access import agent_integration_ids_for_user
from onyx.integrations.call_credentials import (
    mcp_oauth_provider,
    mcp_oauth_server,
    resolve_call_credentials,
)
from onyx.integrations.connections import ConnectionProblem
from onyx.integrations.models import MCPContextTarget
from onyx.integrations.service import (
    get_member_integration,
    get_viewable_integration,
    manages_integration,
)
from onyx.server.features.integrations.models import (
    MCPCompletionRequest,
    MCPCompletionView,
    MCPContextView,
    MCPPromptArgumentView,
    MCPPromptMessageView,
    MCPPromptRequest,
    MCPPromptResultView,
    MCPPromptView,
    MCPResourceContentView,
    MCPResourceReadRequest,
    MCPResourceReadView,
    MCPResourceTemplateView,
    MCPResourceView,
    MCPTemplateVariableView,
)
from onyx.server.features.mcp.client import (
    complete_mcp_argument,
    get_mcp_prompt,
    has_auth_rejection_response,
    is_unreachable_error,
    list_mcp_context,
    read_mcp_resource,
)
from onyx.server.features.mcp.oauth import MCPReauthenticationRequired
from onyx.utils.logger import setup_logger

logger = setup_logger()

# A resource or prompt above these bounds is refused: the chat attaches it
# whole, and a file upload has a lower limit anyway.
MAX_MCP_CONTEXT_BYTES = 20 * 1024 * 1024
MAX_MCP_CONTEXT_PARTS = 20
# A listing past these bounds is refused: the menu shows each item.
MAX_MCP_CONTEXT_ITEMS = 1000
# The protocol caps one completion answer at 100 values.
MAX_COMPLETION_VALUES = 100


def mcp_context_target(
    user: User, integration_id: int, persona_id: int
) -> MCPContextTarget:
    """The server, for a user who can use the integration in a chat of the
    agent. NOT_FOUND otherwise, so the answer does not tell a user without
    access that the integration exists. The session ends before the caller
    waits on the server."""
    with get_session_with_current_tenant() as db_session:
        if integration_id not in agent_integration_ids_for_user(
            user, persona_id, db_session
        ):
            raise OnyxError(OnyxErrorCode.NOT_FOUND, "Integration not found.")
        return _target(
            get_integration_by_id(integration_id, db_session), user, db_session
        )


def capabilities_target(
    user: User, integration_id: int, *, manage: bool
) -> MCPContextTarget:
    """The server, for the integration's page: the admin page reads it with
    the credential that the action refresh uses, for anyone who can view the
    page; a member reads it with the one that a chat uses. An integration
    that is off stays readable only to a user who manages it, as the action
    refresh does."""
    with get_session_with_current_tenant() as db_session:
        integration = (
            get_viewable_integration(user, integration_id, db_session)
            if manage
            else get_member_integration(user, integration_id, db_session)
        )
        return _target(
            integration,
            user,
            db_session,
            require_enabled=not (manage and manages_integration(user, integration)),
        )


def _target(
    integration: Integration | None,
    user: User,
    db_session: Session,
    *,
    require_enabled: bool = True,
) -> MCPContextTarget:
    not_found = OnyxError(OnyxErrorCode.NOT_FOUND, "Integration not found.")
    if integration is None:
        raise not_found
    server = get_mcp_server_for_integration(integration.id, db_session)
    if (
        server is None
        or (require_enabled and not integration.enabled)
        or (
            user.is_anonymous
            and integration.auth_mode is IntegrationAuthMode.INDIVIDUAL
        )
    ):
        raise not_found
    credentials = resolve_call_credentials(integration, user, db_session)
    if isinstance(credentials, ConnectionProblem):
        raise OnyxError(
            OnyxErrorCode.CREDENTIAL_INVALID,
            f"{integration.name} is not connected: {credentials.reason}",
        )
    transport = server.transport or MCPTransport.STREAMABLE_HTTP
    oauth_server = mcp_oauth_server(integration, credentials, transport, db_session)
    return MCPContextTarget(
        integration_id=integration.id,
        integration_name=integration.name,
        server_url=server.server_url,
        transport=transport,
        credentials=credentials,
        oauth=(
            mcp_oauth_provider(oauth_server, credentials)
            if oauth_server is not None
            else None
        ),
    )


def call_mcp_server[R](
    target: MCPContextTarget,
    call: Callable[[str, dict[str, str], MCPTransport, OAuthClientProvider | None], R],
) -> R:
    """Run one client function against the target; each failure becomes an
    OnyxError. A refusal does not mark the credential rejected: like the
    tool listing, these calls lack the headers that a chat request can
    add."""
    try:
        return call(
            target.server_url,
            target.credentials.headers,
            target.transport,
            target.oauth,
        )
    except OnyxError:
        raise
    except Exception as error:
        logger.warning(
            "MCP context call to integration %s failed: %s",
            target.integration_id,
            error,
        )
        if has_auth_rejection_response(error) or isinstance(
            error, MCPReauthenticationRequired
        ):
            raise OnyxError(
                OnyxErrorCode.CREDENTIAL_INVALID,
                f"{target.integration_name} refused the sign-in. Reconnect it in "
                "Customize > Integrations.",
            ) from error
        if is_unreachable_error(error):
            raise OnyxError(
                OnyxErrorCode.BAD_GATEWAY,
                f"Onyx could not reach {target.integration_name}.",
            ) from error
        raise OnyxError(
            OnyxErrorCode.BAD_GATEWAY,
            f"{target.integration_name} returned an error: {error}",
        ) from error


def list_context(target: MCPContextTarget) -> MCPContextView:
    listing = call_mcp_server(
        target,
        lambda url, headers, transport, auth: list_mcp_context(
            url, headers, transport, auth
        ),
    )
    items = (
        len(listing.resources) + len(listing.resource_templates) + len(listing.prompts)
    )
    if items > MAX_MCP_CONTEXT_ITEMS:
        raise OnyxError(
            OnyxErrorCode.PAYLOAD_TOO_LARGE,
            f"{target.integration_name} lists more than {MAX_MCP_CONTEXT_ITEMS} "
            "resources, templates and prompts.",
        )
    view = MCPContextView(
        integration_id=target.integration_id,
        integration_name=target.integration_name,
        resources=[
            MCPResourceView(
                uri=resource.uri,
                name=resource.name,
                title=resource.title,
                description=resource.description,
                mime_type=resource.mime_type,
                size=resource.size,
            )
            for resource in listing.resources
        ],
        resource_templates=[
            MCPResourceTemplateView(
                uri_template=template.uri_template,
                name=template.name,
                title=template.title,
                description=template.description,
                mime_type=template.mime_type,
                variables=template_variables(template.uri_template),
            )
            for template in listing.resource_templates
        ],
        prompts=[
            MCPPromptView(
                name=prompt.name,
                title=prompt.title,
                description=prompt.description,
                arguments=[
                    MCPPromptArgumentView(
                        name=argument.name,
                        title=argument.title,
                        description=argument.description,
                        required=bool(argument.required),
                    )
                    for argument in prompt.arguments or []
                ],
            )
            for prompt in listing.prompts
        ],
        completions=listing.completions,
        protocol_version=listing.protocol_version,
    )
    # Descriptions and names count too: all of it is the server's content.
    _check_size(1, len(view.model_dump_json().encode()), "listing")
    return view


_OPTIONAL_OPERATORS = frozenset(
    {Operator.form_style_query, Operator.form_style_query_continuation}
)


def template_variables(uri_template: str) -> list[MCPTemplateVariableView]:
    """The variables of an RFC 6570 template, in their order. A query
    variable is optional; any other leaves a hole in the URI."""
    variables: dict[str, bool] = {}
    for expression in URITemplate(uri_template).variables:
        required = expression.operator not in _OPTIONAL_OPERATORS
        for name in expression.variable_names:
            variables[name] = variables.get(name, False) or required
    return [
        MCPTemplateVariableView(name=name, required=required)
        for name, required in variables.items()
    ]


def _file_name(uri: str | None, mime_type: str, fallback: str) -> str:
    """The last path segment of the URI, with an extension for the type."""
    parsed = urlparse(uri or "")
    base = posixpath.basename(parsed.path.rstrip("/")) or parsed.netloc
    return ensure_filename_extension(base or fallback, mime_type)


def _base64_size(data: str) -> int:
    return len(data) * 3 // 4


def _check_size(parts: int, total_bytes: int, what: str) -> None:
    if parts > MAX_MCP_CONTEXT_PARTS:
        raise OnyxError(
            OnyxErrorCode.PAYLOAD_TOO_LARGE,
            f"The {what} has more than {MAX_MCP_CONTEXT_PARTS} parts.",
        )
    if total_bytes > MAX_MCP_CONTEXT_BYTES:
        raise OnyxError(
            OnyxErrorCode.PAYLOAD_TOO_LARGE,
            f"The {what} is larger than {MAX_MCP_CONTEXT_BYTES // (1024 * 1024)} MB.",
        )


def read_resource(
    target: MCPContextTarget, request: MCPResourceReadRequest
) -> MCPResourceReadView:
    """Read a resource, or a template expanded with the user's values. The
    URI does not have to be listed: a tool result can link to it."""
    if request.uri_template is not None:
        missing = [
            variable.name
            for variable in template_variables(request.uri_template)
            if variable.required and not request.arguments.get(variable.name)
        ]
        if missing:
            # An empty path variable would name another resource.
            raise OnyxError(
                OnyxErrorCode.INVALID_INPUT,
                f"Give a value for {', '.join(missing)}.",
            )
        values: VariableValueDict = dict(request.arguments)
        uri = URITemplate(request.uri_template).expand(values)
    elif request.uri is not None:
        uri = request.uri
    else:
        raise RuntimeError("Bug: the request validator requires a target")
    result = call_mcp_server(
        target,
        lambda url, headers, transport, auth: read_mcp_resource(
            uri, url, headers, transport, auth
        ),
    )
    _check_size(
        len(result.contents),
        sum(
            len(part.text.encode())
            if isinstance(part, TextResourceContents)
            else _base64_size(part.blob)
            for part in result.contents
        ),
        "resource",
    )
    return MCPResourceReadView(
        integration_id=target.integration_id,
        integration_name=target.integration_name,
        uri=uri,
        contents=[
            MCPResourceContentView(
                uri=part.uri,
                mime_type=part.mime_type,
                file_name=_file_name(
                    part.uri,
                    part.mime_type
                    or (
                        "text/plain"
                        if isinstance(part, TextResourceContents)
                        else "application/octet-stream"
                    ),
                    "resource",
                ),
                text=part.text if isinstance(part, TextResourceContents) else None,
                blob=part.blob if isinstance(part, BlobResourceContents) else None,
            )
            for part in result.contents
        ],
    )


def get_prompt(
    target: MCPContextTarget, request: MCPPromptRequest
) -> MCPPromptResultView:
    result = call_mcp_server(
        target,
        lambda url, headers, transport, auth: get_mcp_prompt(
            request.name, request.arguments, url, headers, transport, auth
        ),
    )
    messages: list[MCPPromptMessageView] = []
    for index, message in enumerate(result.messages):
        block = message.content
        if isinstance(block, TextContent):
            view = MCPPromptMessageView(role=message.role, type="text", text=block.text)
        elif isinstance(block, ImageContent | AudioContent):
            view = MCPPromptMessageView(
                role=message.role,
                type="file",
                data=block.data,
                mime_type=block.mime_type,
                file_name=_file_name(
                    None, block.mime_type, f"{request.name}-{index + 1}"
                ),
            )
        elif isinstance(block, EmbeddedResource):
            resource = block.resource
            view = MCPPromptMessageView(
                role=message.role,
                type="file",
                uri=resource.uri,
                mime_type=resource.mime_type,
                file_name=_file_name(
                    resource.uri,
                    resource.mime_type
                    or (
                        "text/plain"
                        if isinstance(resource, TextResourceContents)
                        else "application/octet-stream"
                    ),
                    f"{request.name}-{index + 1}",
                ),
                text=(
                    resource.text
                    if isinstance(resource, TextResourceContents)
                    else None
                ),
                data=(
                    resource.blob
                    if isinstance(resource, BlobResourceContents)
                    else None
                ),
            )
        elif isinstance(block, ResourceLink):
            view = MCPPromptMessageView(
                role=message.role,
                type="resource_link",
                uri=block.uri,
                name=block.title or block.name,
                mime_type=block.mime_type,
            )
        else:
            continue
        messages.append(view)
    # The JSON of each message counts its names and URIs, not only its data.
    _check_size(
        len(messages),
        len((result.description or "").encode())
        + sum(len(view.model_dump_json().encode()) for view in messages),
        "prompt",
    )
    return MCPPromptResultView(
        integration_id=target.integration_id,
        integration_name=target.integration_name,
        description=result.description,
        messages=messages,
    )


def complete_argument(
    target: MCPContextTarget, request: MCPCompletionRequest
) -> MCPCompletionView:
    ref: PromptReference | ResourceTemplateReference = (
        PromptReference(name=request.prompt_name)
        if request.prompt_name is not None
        else ResourceTemplateReference(uri=request.uri_template or "")
    )
    completion = call_mcp_server(
        target,
        lambda url, headers, transport, auth: complete_mcp_argument(
            ref,
            {"name": request.argument_name, "value": request.value},
            request.context_arguments,
            url,
            headers,
            transport,
            auth,
        ),
    )
    shown = completion.values[:MAX_COMPLETION_VALUES]
    return MCPCompletionView(
        values=shown,
        # A server can give the total of its matches instead of hasMore.
        has_more=bool(completion.has_more)
        or len(completion.values) > len(shown)
        or (completion.total is not None and completion.total > len(shown)),
    )
