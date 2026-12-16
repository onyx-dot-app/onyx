from collections import Counter
from collections.abc import Callable, Mapping, Sequence

from mcp.types import Tool as MCPLibTool
from mitmproxy import http
from sqlalchemy.orm import Session

from onyx.db.enums import (
    IntegrationActionPolicyValue,
    IntegrationActionSource,
    IntegrationAuthMethod,
    IntegrationKind,
    MCPTransport,
)
from onyx.db.integration import list_integration_actions
from onyx.db.models import Integration, IntegrationAction, User
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.integrations.call_credentials import (
    mark_credential_rejected,
    mcp_oauth_provider,
    mcp_oauth_server,
    resolve_call_credentials,
)
from onyx.integrations.connection_models import (
    ConnectionSecret,
    credential_refused_detail,
)
from onyx.integrations.connections import (
    ConnectionProblem,
    MissingHeaderValueError,
    literal_headers,
    render_headers,
)
from onyx.integrations.integration_catalog import (
    catalog_product_of,
    load_mcp_server_config,
)
from onyx.integrations.kinds.base import IntegrationKindHandler
from onyx.integrations.kinds.models import ChatToolContext
from onyx.integrations.models import (
    CallCredentials,
    IntegrationActionSpec,
    MatchedIntegrationAction,
    McpEndpoint,
    McpServerActions,
    McpServerConfig,
    RequestMatch,
    default_action_policy,
)
from onyx.integrations.policy import stored_default_policy
from onyx.sandbox_proxy.matching import ProxiedRequest
from onyx.sandbox_proxy.mcp_jsonrpc import (
    MCP_UNCLASSIFIABLE_ACTION_TYPE,
    classify_mcp_request,
)
from onyx.sandbox_proxy.models import McpRpcKind
from onyx.sandbox_proxy.resolvers.mcp_matching import (
    IntegrationMatchTarget,
    match_request,
    parse_target,
)
from onyx.server.features.mcp.client import (
    discover_mcp_tools,
    has_auth_rejection_response,
    has_unauthorized_response,
    is_server_refusal,
)
from onyx.server.features.mcp.models import MCPToolListing, OnyxChatMeta
from onyx.server.features.mcp.oauth import (
    MCPInsufficientScope,
    MCPReauthenticationRequired,
)
from onyx.tools.interface import Tool
from onyx.tools.tool_implementations.mcp.mcp_tool import MCPTool
from onyx.utils.logger import setup_logger
from onyx.utils.threadpool_concurrency import run_functions_tuples_in_parallel

logger = setup_logger()


def mcp_tool_action_spec(
    tool: MCPLibTool, key: str, mcp_server_id: int | None
) -> IntegrationActionSpec:
    annotations = tool.annotations
    read_only = annotations.read_only_hint if annotations is not None else None
    return IntegrationActionSpec(
        key=key,
        mcp_server_id=mcp_server_id,
        source=IntegrationActionSource.MCP,
        display_name=tool.title
        or (annotations.title if annotations is not None else None)
        or tool.name,
        description=tool.description,
        read_only=read_only,
        default_policy=default_action_policy(read_only),
        input_schema=tool.input_schema,
        output_schema=tool.output_schema,
    )


def fetch_mcp_actions(
    integration: Integration,
    acting_user: User | None,
    db_session: Session,
    *,
    reject_credentials: bool = True,
    renew_token: bool = True,
) -> McpServerActions:
    """Ask each MCP server of the integration that is on for its tools, in
    parallel, with the credential of ``acting_user``: the organization
    connection of a shared integration, or the connection of ``acting_user``
    on an individual one. With no usable OAuth sign-in, each server is asked
    with none, as Google's servers allow for their tool list. A server
    that fails is left out of the result and does not stop the others. Raises
    a 400 when every server fails for its credential. Without
    ``reject_credentials``, a refusal does not mark the credential rejected:
    the listing lacks the headers that a chat request can add. Without
    ``renew_token``, a server that refuses the OAuth access token refuses
    the listing: the token is not renewed and sent again."""
    return prepare_mcp_actions_fetch(
        integration,
        acting_user,
        db_session,
        reject_credentials=reject_credentials,
        renew_token=renew_token,
    )()


def prepare_mcp_actions_fetch(
    integration: Integration,
    acting_user: User | None,
    db_session: Session,
    *,
    reject_credentials: bool = True,
    renew_token: bool = True,
    pending_google: tuple[McpServerConfig, frozenset[str], str] | None = None,
) -> Callable[[], McpServerActions]:
    """``fetch_mcp_actions`` in two steps: this call reads the database, and
    the call that it returns asks the servers and does not use
    ``db_session``."""
    if pending_google is not None:
        # Validate a replacement before it can displace the working credential.
        config, urls, token = pending_google
        if not urls or frozenset(e.url for e in config.enabled_endpoints) != urls:
            raise OnyxError(
                OnyxErrorCode.INVALID_INPUT,
                "The Google servers changed. Connect again.",
            )
        resolved = CallCredentials(
            integration_id=integration.id,
            auth_method=integration.auth_method,
            connection_id=None,
            connection_user_id=None,
            headers={"Authorization": f"Bearer {token}"},
        )
        reject_credentials = renew_token = False
    else:
        config = McpServerKindHandler().load_config(integration, db_session)
        resolved = resolve_call_credentials(integration, acting_user, db_session)
    endpoints = config.enabled_endpoints
    if (
        isinstance(resolved, ConnectionProblem)
        and integration.auth_method is not IntegrationAuthMethod.OAUTH2
    ):
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            f"Connect {integration.name} first to load its actions.",
        )
    credentials = None if isinstance(resolved, ConnectionProblem) else resolved
    # Without the OAuth provider, the listing sends the access token in the
    # headers, as for SSE, and nothing renews it.
    oauth_server = (
        mcp_oauth_server(integration, credentials, config, db_session)
        if credentials is not None and renew_token
        else None
    )
    headers = (
        credentials.headers
        if credentials is not None
        else {
            name: value
            for name, value in literal_headers(integration.header_template).items()
            if name.lower() != "authorization"
        }
    )
    integration_id = integration.id
    name = integration.name
    auth_method = integration.auth_method

    def load(endpoint: McpEndpoint) -> MCPToolListing | Exception:
        try:
            return discover_mcp_tools(
                endpoint.url,
                headers,
                endpoint.transport or MCPTransport.STREAMABLE_HTTP,
                (
                    mcp_oauth_provider(
                        oauth_server.model_copy(
                            update={
                                "id": endpoint.mcp_server_id,
                                "server_url": endpoint.url,
                            }
                        ),
                        credentials,
                    )
                    if oauth_server is not None
                    and credentials is not None
                    and endpoint.transport is not MCPTransport.SSE
                    else None
                ),
            )
        except Exception as error:
            return error

    def fetch() -> McpServerActions:
        results: list[MCPToolListing | Exception] = run_functions_tuples_in_parallel(
            [(load, (endpoint,)) for endpoint in endpoints]
        )
        actions: list[IntegrationActionSpec] = []
        listings: list[MCPToolListing] = []
        listed_server_ids: list[int] = []
        # The servers share one credential: only a refusal by every server
        # shows that the credential is bad, not a server's own failure.
        refusals: list[str | None] = []
        for endpoint, result in zip(endpoints, results, strict=True):
            if not isinstance(result, Exception):
                actions.extend(mcp_action_specs(result.tools, endpoint))
                listings.append(result)
                listed_server_ids.append(endpoint.mcp_server_id)
                continue
            logger.info(
                "MCP server %s of integration %s gave no tools: %s",
                endpoint.mcp_server_id,
                integration_id,
                result,
            )
            rejected_token_fingerprint = (
                result.rejected_token_fingerprint
                if isinstance(result, MCPReauthenticationRequired)
                else None
            )
            if not isinstance(result, MCPInsufficientScope) and (
                rejected_token_fingerprint is not None
                or has_unauthorized_response(result)
            ):
                refusals.append(rejected_token_fingerprint)
        if (
            reject_credentials
            and credentials is not None
            and refusals
            and len(refusals) == len(endpoints)
        ):
            for rejected_token_fingerprint in refusals:
                mark_credential_rejected(
                    credentials, rejected_token_fingerprint=rejected_token_fingerprint
                )
        errors = [result for result in results if isinstance(result, Exception)]
        if endpoints and len(errors) == len(endpoints):
            # Only a refusal by every server is a refusal of the integration.
            error = next(
                (
                    failure
                    for failure in errors
                    if not is_server_refusal(failure)
                    and not isinstance(
                        failure, (MCPInsufficientScope, MCPReauthenticationRequired)
                    )
                ),
                errors[0],
            )
            if credentials is None:
                raise OnyxError(
                    OnyxErrorCode.INVALID_INPUT,
                    f"Connect {name} first to load its actions.",
                ) from error
            if isinstance(error, MCPInsufficientScope):
                raise OnyxError(
                    OnyxErrorCode.CREDENTIAL_INVALID,
                    f"{name} needs more access to list its tools. "
                    "Connect it again, or ask your admin about its permissions.",
                ) from error
            if isinstance(
                error, MCPReauthenticationRequired
            ) or has_auth_rejection_response(error):
                raise OnyxError(
                    OnyxErrorCode.CREDENTIAL_INVALID,
                    credential_refused_detail(name, auth_method),
                ) from error
            raise error
        # The listing stays fresh only as long as every server says.
        ttls = [
            listing.refresh_ttl_seconds
            for listing in listings
            if listing.refresh_ttl_seconds is not None
        ]
        return McpServerActions(
            actions=actions,
            instructions=next(
                (listing.instructions for listing in listings if listing.instructions),
                None,
            ),
            refresh_ttl_seconds=(
                min(ttls) if ttls and len(ttls) == len(endpoints) else None
            ),
            listed_server_ids=listed_server_ids,
        )

    return fetch


def check_mcp_credential_fields(
    integration: Integration,
    fields: Mapping[str, str],
    user_email: str | None,
    db_session: Session,
) -> None:
    """Ask the MCP server of an API key integration for its tools with the
    headers that ``fields`` give. Raises CREDENTIAL_INVALID when the server
    refuses them. Other failures only log, so a save does not wait for a
    server that is down."""
    if (
        integration.kind is not IntegrationKind.MCP
        or integration.auth_method is not IntegrationAuthMethod.API_KEY
    ):
        return
    server = (
        McpServerKindHandler().load_config(integration, db_session).sign_in_endpoint
    )
    if server is None:
        return
    try:
        headers = render_headers(
            integration.header_template,
            ConnectionSecret(fields=dict(fields)),
            extra_values={"user_email": user_email} if user_email else None,
        )
    except MissingHeaderValueError:
        return
    try:
        discover_mcp_tools(
            server.url,
            headers,
            transport=server.transport or MCPTransport.STREAMABLE_HTTP,
        )
    except Exception as error:
        if has_auth_rejection_response(error):
            raise OnyxError(
                OnyxErrorCode.CREDENTIAL_INVALID,
                f"{integration.name} refused the key. Check it and try again.",
            ) from error
        logger.warning(
            "Could not check the key of integration %s: %s", integration.id, error
        )


def mcp_action_specs(
    tools: Sequence[MCPLibTool], endpoint: McpEndpoint
) -> list[IntegrationActionSpec]:
    """One spec for each tool name of one server; the first tool of a name
    wins."""
    specs: dict[str, IntegrationActionSpec] = {}
    for tool in tools:
        if not tool.name or tool.name in specs:
            continue
        try:
            specs[tool.name] = mcp_tool_action_spec(
                tool, tool.name, endpoint.mcp_server_id
            )
        except ValueError as e:
            raise OnyxError(OnyxErrorCode.INVALID_INPUT, str(e)) from e
    return list(specs.values())


def _blocked_unclassifiable(
    integration_id: int, description: str, path_prefix_length: int
) -> RequestMatch:
    return RequestMatch(
        actions=[
            MatchedIntegrationAction(
                integration_id=integration_id,
                action_key=MCP_UNCLASSIFIABLE_ACTION_TYPE,
                display_name="Unrecognized MCP request",
                description=description,
                default_policy=IntegrationActionPolicyValue.BLOCKED,
            )
        ],
        path_prefix_length=path_prefix_length,
    )


class McpServerKindHandler(IntegrationKindHandler):
    """An MCP server. Its actions are the tools of the server, stored as
    ``integration_action`` rows by ``fetch_mcp_actions``."""

    def load_config(
        self, integration: Integration, db_session: Session
    ) -> McpServerConfig:
        config = load_mcp_server_config(integration, db_session)
        if not config.endpoints:
            raise OnyxError(
                OnyxErrorCode.NOT_FOUND,
                f"Integration {integration.id} has no MCP server settings.",
            )
        return config

    def build_chat_tools(
        self,
        integration: Integration,
        actions: Sequence[IntegrationAction],
        ctx: ChatToolContext,
        db_session: Session,
    ) -> list[Tool]:
        """One tool for each action of a server that is on. A call goes to
        the server of its action."""
        if not actions:
            return []
        config = (
            ctx.config
            if isinstance(ctx.config, McpServerConfig)
            else self.load_config(integration, db_session)
        )
        routed = [
            (action, endpoint)
            for action in actions
            if (endpoint := config.route(action.mcp_server_id)) is not None
        ]
        if not routed:
            return []
        oauth_server = mcp_oauth_server(
            integration, ctx.credentials, config, db_session
        )
        catalog_products = {
            endpoint.mcp_server_id: catalog_product_of(endpoint.url)
            for _, endpoint in routed
        }
        return [
            MCPTool(
                integration_id=integration.id,
                integration_name=integration.name,
                namespace_description=integration.description,
                server_url=endpoint.url,
                mcp_server_id=endpoint.mcp_server_id,
                transport=endpoint.transport,
                action_id=action.id,
                tool_name=action.key,
                server_name=endpoint.name,
                display_name=action.display_name,
                tool_description=action.description or "",
                tool_definition=action.input_schema or {},
                output_schema=action.output_schema,
                acting_user_id=ctx.user_id,
                credentials=ctx.credentials,
                oauth_server=(
                    oauth_server.model_copy(
                        update={
                            "id": endpoint.mcp_server_id,
                            "server_url": endpoint.url,
                        }
                    )
                    if oauth_server is not None
                    and endpoint.transport is not MCPTransport.SSE
                    else None
                ),
                additional_headers=ctx.mcp_headers,
                approval=ctx.approval_for(action.id),
                chat_session_id=ctx.chat_session_id,
                chat_meta=(
                    OnyxChatMeta(
                        chat_session_id=ctx.chat_session_id, files=ctx.session_files
                    )
                    if endpoint.sends_chat_file_ids and ctx.chat_session_id is not None
                    else None
                ),
                file_fields=(
                    match.product.file_fields.get(action.key)
                    if (match := catalog_products[endpoint.mcp_server_id]) is not None
                    else None
                ),
            )
            for action, endpoint in routed
        ]

    def match_request(
        self,
        integration: Integration,
        target: IntegrationMatchTarget,
        request: ProxiedRequest,
        db_session: Session,
    ) -> RequestMatch | None:
        """The host and the path prefix of the server URL attribute the
        request, and the JSON-RPC body gives the tools. The caller picks the
        longest prefix when servers share a host."""
        if request.url is None or target.endpoint is None:
            return None
        proxied = http.Request.make(
            request.method,
            request.url,
            content=request.body or b"",
            headers=[
                (name.encode(), value.encode())
                for name, value in request.headers.items()
            ],
        )
        if match_request((target.endpoint,), proxied) is None:
            return None
        prefix_length = len(target.endpoint.path_prefix)

        try:
            classification = classify_mcp_request(proxied)
        except Exception:
            logger.exception("mcp_match_error integration=%s; denying", integration.id)
            return _blocked_unclassifiable(
                integration.id, "MCP gating failed; blocked.", prefix_length
            )
        if classification.kind is McpRpcKind.PLUMBING:
            return RequestMatch(actions=[], path_prefix_length=prefix_length)
        if classification.kind is McpRpcKind.UNCLASSIFIABLE:
            path = (proxied.path or "").split("?", 1)[0]
            return _blocked_unclassifiable(
                integration.id,
                f"{request.method} {path} could not be parsed "
                "as an MCP tool call or protocol message; blocked.",
                prefix_length,
            )

        endpoint = next(
            (
                endpoint
                for endpoint in load_mcp_server_config(
                    integration, db_session
                ).enabled_endpoints
                if parse_target(integration.id, endpoint.url) == target.endpoint
            ),
            None,
        )
        # A cached target can outlive its server. It still claims the request,
        # so a broader integration on the host cannot send its own credential,
        # and a tool name with no server would miss the policies of its tools.
        if endpoint is None:
            return _blocked_unclassifiable(
                integration.id,
                f"The {integration.name} server at this address is no longer on; "
                "blocked.",
                prefix_length,
            )
        # The actions are the tools of this server. An unavailable action
        # keeps its id, so its saved settings apply; its default is Ask until
        # a listing confirms it.
        stored = {
            action.key: action
            for action in list_integration_actions(integration.id, db_session)
            if action.mcp_server_id == endpoint.mcp_server_id
        }
        counts: Counter[str] = Counter(classification.tool_names)
        actions = [
            MatchedIntegrationAction(
                integration_id=integration.id,
                action_key=tool_name,
                display_name=tool_name,
                description=(
                    f"Call the “{tool_name}” tool on {integration.name}."
                    + (f" This request invokes it {count} times." if count > 1 else "")
                ),
                default_policy=stored_default_policy(action := stored.get(tool_name)),
                action_id=action.id if action is not None else None,
            )
            for tool_name, count in counts.items()
        ]
        return RequestMatch(
            actions=actions,
            path_prefix_length=prefix_length,
            mcp_server_id=endpoint.mcp_server_id,
        )
