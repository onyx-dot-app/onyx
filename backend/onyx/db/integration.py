from collections.abc import Collection, Mapping, Sequence
from typing import Any
from uuid import UUID

from sqlalchemy import ColumnElement, Select, delete, func, select, true, tuple_, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import InstrumentedAttribute, Session, selectinload

from onyx.db.enums import (
    ApiAppType,
    ExternalAppType,
    IntegrationActionPolicyValue,
    IntegrationActionSource,
    IntegrationAuthMethod,
    IntegrationAuthMode,
    IntegrationKind,
    IntegrationOAuthProviderMode,
    MCPTransport,
    PluginInstallationPolicy,
)
from onyx.db.external_app import delete_external_app__no_commit
from onyx.db.models import (
    ApiApp,
    ExternalApp,
    Integration,
    IntegrationAction,
    IntegrationActionPolicy,
    IntegrationConnection,
    IntegrationOAuthClient,
    MCPServer,
    Tool,
)
from onyx.db.utils import UnsetType, is_set
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.integrations.connection_models import read_oauth_client
from onyx.integrations.models import IntegrationActionSpec, default_action_policy
from onyx.tools.tool_implementations.api_app.openapi_parsing import (
    inline_path_parameters,
    openapi_to_url,
)


def get_integration_by_id(
    integration_id: int, db_session: Session
) -> Integration | None:
    return db_session.get(Integration, integration_id)


def list_integrations(db_session: Session) -> list[Integration]:
    return list(db_session.scalars(select(Integration).order_by(Integration.id)).all())


def _servers_with_available_actions(integration_id: int) -> Select[tuple[int | None]]:
    return select(IntegrationAction.mcp_server_id).where(
        IntegrationAction.integration_id == integration_id,
        IntegrationAction.available.is_(True),
        IntegrationAction.mcp_server_id.is_not(None),
    )


def loaded_mcp_server_ids(integration_id: int, db_session: Session) -> set[int]:
    """The MCP servers of the integration that have an available action. A
    sign-in lists the others with the new sign-in: a member's own listing can
    see tools that an earlier listing did not."""
    return {
        server_id
        for server_id in db_session.scalars(
            _servers_with_available_actions(integration_id).distinct()
        )
        if server_id is not None
    }


def listed_mcp_server_ids(integration_id: int, db_session: Session) -> set[int]:
    """The MCP servers of the integration whose tools a listing loaded: a
    server with an available action, or one whose listing answered, also with
    no tools (``mcp_server.last_refreshed_at``). The admin views warn about
    the others."""
    listed = select(MCPServer.id).where(
        MCPServer.integration_id == integration_id,
        MCPServer.last_refreshed_at.is_not(None),
    )
    return {
        server_id
        for server_id in db_session.scalars(
            _servers_with_available_actions(integration_id).union(listed)
        )
        if server_id is not None
    }


def get_integration_of_mcp_server(
    mcp_server_id: int, db_session: Session
) -> Integration | None:
    return db_session.scalar(
        select(Integration)
        .join(MCPServer, MCPServer.integration_id == Integration.id)
        .where(MCPServer.id == mcp_server_id)
    )


def list_mcp_servers(integration_id: int, db_session: Session) -> list[MCPServer]:
    """The MCP servers of an integration, oldest first, whether on or off."""
    return list(
        db_session.scalars(
            select(MCPServer)
            .where(MCPServer.integration_id == integration_id)
            .order_by(MCPServer.id)
        ).all()
    )


def set_integration_description_if_empty__no_commit(
    integration_id: int, description: str, db_session: Session
) -> None:
    integration = get_integration_by_id(integration_id, db_session)
    if integration is not None and not (integration.description or "").strip():
        integration.description = description


def get_external_app_for_integration(
    integration_id: int, db_session: Session
) -> ExternalApp | None:
    return db_session.scalar(
        select(ExternalApp)
        .join(Integration, Integration.external_app_id == ExternalApp.id)
        .where(Integration.id == integration_id)
    )


def _only(integration_id: int | None) -> ColumnElement[bool]:
    return true() if integration_id is None else Integration.id == integration_id


def list_mcp_server_urls(
    db_session: Session, integration_id: int | None = None
) -> list[tuple[int, str]]:
    """``(integration_id, server_url)`` of each MCP server that is on, or of
    only ``integration_id``."""
    return list(
        db_session.execute(
            select(Integration.id, MCPServer.server_url)
            .join(MCPServer, MCPServer.integration_id == Integration.id)
            .where(_only(integration_id), MCPServer.enabled.is_(True))
            .order_by(Integration.id, MCPServer.id)
        ).tuples()
    )


def list_api_apps(
    db_session: Session, integration_id: int | None = None
) -> list[tuple[int, ApiApp]]:
    """``(integration_id, api_app)`` of each REST or GraphQL app, or of
    only ``integration_id``."""
    return list(
        db_session.execute(
            select(Integration.id, ApiApp)
            .join(ApiApp, ApiApp.id == Integration.api_app_id)
            .where(_only(integration_id))
            .order_by(Integration.id)
        ).tuples()
    )


def list_external_apps(
    db_session: Session, integration_id: int | None = None
) -> list[tuple[int, ExternalApp]]:
    """``(integration_id, external_app)`` of each preset or custom app,
    or of only ``integration_id``."""
    return list(
        db_session.execute(
            select(Integration.id, ExternalApp)
            .join(ExternalApp, ExternalApp.id == Integration.external_app_id)
            .where(_only(integration_id))
            .order_by(Integration.id)
        ).tuples()
    )


def get_openapi_tool_for_integration(
    integration_id: int, db_session: Session
) -> Tool | None:
    return db_session.scalar(
        select(Tool)
        .join(Integration, Integration.tool_id == Tool.id)
        .where(
            Integration.id == integration_id,
            Tool.openapi_schema.is_not(None),
        )
    )


def list_api_apps_by_integration(
    integration_ids: Collection[int], db_session: Session
) -> dict[int, ApiApp]:
    if not integration_ids:
        return {}
    return dict(
        db_session.execute(
            select(Integration.id, ApiApp)
            .join(ApiApp, ApiApp.id == Integration.api_app_id)
            .where(Integration.id.in_(integration_ids))
        )
        .tuples()
        .all()
    )


def get_api_app_for_integration(
    integration_id: int, db_session: Session
) -> ApiApp | None:
    return db_session.scalar(
        select(ApiApp)
        .join(Integration, Integration.api_app_id == ApiApp.id)
        .where(Integration.id == integration_id)
    )


def get_integration_by_kind_row(
    kind_row_id: InstrumentedAttribute[int | None], row_id: int, db_session: Session
) -> Integration | None:
    """The integration of an API kind row, such as ``Integration.tool_id``."""
    return db_session.scalar(select(Integration).where(kind_row_id == row_id))


def _openapi_tools_with_integration() -> Select[
    tuple[Tool, Integration, IntegrationConnection]
]:
    return (
        select(Tool, Integration, IntegrationConnection)
        .join(Integration, Integration.tool_id == Tool.id)
        .outerjoin(
            IntegrationConnection,
            (IntegrationConnection.integration_id == Integration.id)
            & IntegrationConnection.user_id.is_(None),
        )
        .where(Tool.openapi_schema.is_not(None))
    )


def list_openapi_tools_with_integration(
    db_session: Session,
) -> list[tuple[Tool, Integration, IntegrationConnection | None]]:
    """Each OpenAPI tool with its integration and organization connection."""
    return [
        (tool, integration, organization)
        for tool, integration, organization in db_session.execute(
            _openapi_tools_with_integration().order_by(Tool.id)
        ).tuples()
    ]


def get_openapi_tool_with_integration(
    tool_id: int, db_session: Session
) -> tuple[Tool, Integration, IntegrationConnection | None] | None:
    row = db_session.execute(
        _openapi_tools_with_integration().where(Tool.id == tool_id)
    ).one_or_none()
    return (row[0], row[1], row[2]) if row is not None else None


def _mcp_tools_with_integration() -> Select[
    tuple[Tool, Integration, IntegrationConnection]
]:
    return (
        select(Tool, Integration, IntegrationConnection)
        .join(MCPServer, MCPServer.id == Tool.mcp_server_id)
        .join(Integration, Integration.id == MCPServer.integration_id)
        .outerjoin(
            IntegrationConnection,
            (IntegrationConnection.integration_id == Integration.id)
            & IntegrationConnection.user_id.is_(None),
        )
    )


def list_mcp_tools_with_integration(
    db_session: Session,
) -> list[tuple[Tool, Integration, IntegrationConnection | None]]:
    """Each MCP tool row with its integration and organization connection."""
    return [
        (tool, integration, organization)
        for tool, integration, organization in db_session.execute(
            _mcp_tools_with_integration().order_by(Tool.id)
        ).tuples()
    ]


def get_mcp_tool_with_integration(
    tool_id: int, db_session: Session
) -> tuple[Tool, Integration, IntegrationConnection | None] | None:
    row = db_session.execute(
        _mcp_tools_with_integration().where(Tool.id == tool_id)
    ).one_or_none()
    return (row[0], row[1], row[2]) if row is not None else None


def list_unwritten_api_integration_ids(
    db_session: Session, integration_ids: Collection[int] | None = None
) -> list[int]:
    """The API integrations, of ``integration_ids`` when given, that have no
    available action: their actions were never written from their settings."""
    query = select(Integration.id).where(
        Integration.kind == IntegrationKind.API,
        ~select(IntegrationAction.id)
        .where(
            IntegrationAction.integration_id == Integration.id,
            IntegrationAction.available,
        )
        .exists(),
    )
    if integration_ids is not None:
        query = query.where(Integration.id.in_(integration_ids))
    return list(db_session.scalars(query.order_by(Integration.id)))


def check_integration_action_ids(
    integration_id: int, action_ids: Collection[int], db_session: Session
) -> None:
    """Refuse an id that is not a stored action of the integration."""
    if not action_ids:
        return
    known = set(
        db_session.scalars(
            select(IntegrationAction.id).where(
                IntegrationAction.integration_id == integration_id,
                IntegrationAction.id.in_(action_ids),
            )
        )
    )
    unknown = sorted(set(action_ids) - known)
    if unknown:
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            "Unknown actions: " + ", ".join(str(action_id) for action_id in unknown),
        )


def get_integration_action(
    action_id: int, db_session: Session
) -> IntegrationAction | None:
    return db_session.get(IntegrationAction, action_id)


def get_action_integration_ids(
    action_ids: Collection[int], db_session: Session
) -> dict[int, int]:
    """The integration id of each of the ids that is a stored action."""
    if not action_ids:
        return {}
    return dict(
        db_session.execute(
            select(IntegrationAction.id, IntegrationAction.integration_id).where(
                IntegrationAction.id.in_(action_ids)
            )
        )
        .tuples()
        .all()
    )


def list_integration_actions(
    integration_id: int, db_session: Session
) -> list[IntegrationAction]:
    return list(
        db_session.scalars(
            select(IntegrationAction)
            .options(selectinload(IntegrationAction.mcp_server))
            .where(IntegrationAction.integration_id == integration_id)
            .order_by(IntegrationAction.id)
        ).all()
    )


def count_integration_actions(
    integration_ids: Collection[int], db_session: Session
) -> dict[int, int]:
    counts = dict.fromkeys(integration_ids, 0)
    if not integration_ids:
        return counts
    for integration_id, count in db_session.execute(
        select(IntegrationAction.integration_id, func.count())
        .where(
            IntegrationAction.integration_id.in_(integration_ids),
            IntegrationAction.available,
        )
        .group_by(IntegrationAction.integration_id)
    ).tuples():
        counts[integration_id] = count
    return counts


def list_integration_actions_by_id(
    integration_ids: Collection[int], db_session: Session
) -> dict[int, list[IntegrationAction]]:
    actions: dict[int, list[IntegrationAction]] = {key: [] for key in integration_ids}
    if not integration_ids:
        return actions
    for action in db_session.scalars(
        select(IntegrationAction)
        .options(selectinload(IntegrationAction.mcp_server))
        .where(IntegrationAction.integration_id.in_(integration_ids))
        .order_by(IntegrationAction.id)
    ):
        actions[action.integration_id].append(action)
    return actions


def list_external_apps_by_integration(
    integration_ids: Collection[int], db_session: Session
) -> dict[int, ExternalApp]:
    """The ``external_app`` row of each integration that has one."""
    if not integration_ids:
        return {}
    return dict(
        db_session.execute(
            select(Integration.id, ExternalApp)
            .join(ExternalApp, ExternalApp.id == Integration.external_app_id)
            .where(Integration.id.in_(integration_ids))
        )
        .tuples()
        .all()
    )


def get_extra_server_urls(
    integration_ids: Collection[int], db_session: Session
) -> dict[int, list[str]]:
    if not integration_ids:
        return {}
    return {
        integration_id: list(urls)
        for integration_id, urls in db_session.execute(
            select(Integration.id, Integration.extra_server_urls).where(
                Integration.id.in_(integration_ids),
                func.cardinality(Integration.extra_server_urls) > 0,
            )
        ).tuples()
    }


def list_mcp_servers_by_integration(
    integration_ids: Collection[int], db_session: Session
) -> dict[int, list[MCPServer]]:
    """The ``mcp_server`` rows of each integration that has some, oldest
    first, whether on or off."""
    servers: dict[int, list[MCPServer]] = {}
    if not integration_ids:
        return servers
    for server in db_session.scalars(
        select(MCPServer)
        .where(MCPServer.integration_id.in_(integration_ids))
        .order_by(MCPServer.id)
    ):
        servers.setdefault(server.integration_id, []).append(server)
    return servers


def lock_integration__no_commit(integration_id: int, db_session: Session) -> None:
    """Locks the integration row, then expires the session, so the reads that
    follow see what other transactions committed before the lock. Raises
    NOT_FOUND when another transaction deleted the row."""
    db_session.flush()
    locked = db_session.scalar(
        select(Integration.id).where(Integration.id == integration_id).with_for_update()
    )
    db_session.expire_all()
    if locked is None:
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "Integration not found.")


_DEFAULT_POLICY_CAUTION: dict[IntegrationActionPolicyValue, int] = {
    IntegrationActionPolicyValue.ALLOW: 0,
    IntegrationActionPolicyValue.AUTO: 1,
    IntegrationActionPolicyValue.ASK: 2,
    IntegrationActionPolicyValue.BLOCKED: 3,
}


def _more_cautious(spec: IntegrationActionSpec, action: IntegrationAction) -> bool:
    """The spec removes the read-only mark of the action or gives it a
    stricter default policy. Both are of the spec's server."""
    return (action.read_only is True and spec.read_only is not True) or (
        _DEFAULT_POLICY_CAUTION[spec.default_policy]
        > _DEFAULT_POLICY_CAUTION[
            default_action_policy(
                action.read_only, spec.confirms_actions, stored=action.default_policy
            )
        ]
    )


def replace_integration_actions__no_commit(
    integration_id: int,
    sources: Collection[IntegrationActionSource],
    specs: Sequence[IntegrationActionSpec],
    db_session: Session,
    *,
    authoritative: bool,
    listed_mcp_server_ids: Collection[int] | None = None,
) -> None:
    """Upsert each spec by its server and key and make its row available, so
    a row keeps its id while the tool exists. If two specs have the same
    server and key, the first one wins. Locks the integration row, so two
    syncs of one integration run one at a time; the unique key and ON
    CONFLICT also keep one row for each server and key.

    An ``authoritative`` listing sees each action of ``sources``: it
    deletes the rows of those sources that it leaves out, with their
    policies and agent and task settings. With ``listed_mcp_server_ids`` (an
    MCP listing), it deletes only tools of those servers, the ones that
    answered: the actions of a server that is off or did not answer stay. Any
    other listing only adds and updates rows, and cannot make an existing
    action less cautious (remove its read-only mark or relax its default
    policy)."""
    db_session.execute(
        select(Integration.id).where(Integration.id == integration_id).with_for_update()
    )
    existing_by_key = {
        (action.mcp_server_id, action.key): action
        for action in list_integration_actions(integration_id, db_session)
    }
    rows: dict[tuple[int | None, str], dict[str, Any]] = {}
    for spec in specs:
        identity = (spec.mcp_server_id, spec.key)
        if identity in rows:
            continue
        existing = existing_by_key.get(identity)
        # A row that no listing has confirmed takes the listing's values.
        if (
            existing is not None
            and existing.available
            and not authoritative
            and not _more_cautious(spec, existing)
        ):
            spec = spec.model_copy(
                update={
                    "read_only": existing.read_only,
                    "default_policy": existing.default_policy,
                }
            )
        rows[identity] = {
            "integration_id": integration_id,
            "mcp_server_id": spec.mcp_server_id,
            "key": spec.key,
            "source": spec.source,
            "display_name": spec.display_name,
            "description": spec.description,
            "read_only": spec.read_only,
            "default_policy": spec.default_policy,
            "input_schema": spec.input_schema,
            "output_schema": spec.output_schema,
            "http_method": spec.http_method,
            "path_template": spec.path_template,
            "available": True,
        }
    if rows:
        insert = pg_insert(IntegrationAction).values(list(rows.values()))
        columns = [
            column
            for column in next(iter(rows.values()))
            if column not in ("integration_id", "key")
        ]
        stored = IntegrationAction.__table__.c
        db_session.execute(
            insert.on_conflict_do_update(
                # uq_integration_action_integration_key
                index_elements=[
                    IntegrationAction.integration_id,
                    func.coalesce(IntegrationAction.mcp_server_id, 0),
                    IntegrationAction.key,
                ],
                set_={
                    **{column: insert.excluded[column] for column in columns},
                    "updated_at": func.now(),
                },
                # A row that the listing does not change keeps its updated_at.
                where=tuple_(*(stored[column] for column in columns)).is_distinct_from(
                    tuple_(*(insert.excluded[column] for column in columns))
                ),
            )
        )
    stale = [
        action.id
        for identity, action in existing_by_key.items()
        if authoritative
        and action.source in sources
        and identity not in rows
        and (
            listed_mcp_server_ids is None
            or action.mcp_server_id in listed_mcp_server_ids
        )
    ]
    if stale:
        db_session.execute(
            delete(IntegrationAction)
            .where(IntegrationAction.id.in_(stale))
            .execution_options(synchronize_session=False)
        )
    if listed_mcp_server_ids:
        # A listing that answered, also with no tools, loaded its servers.
        db_session.execute(
            update(MCPServer)
            .where(
                MCPServer.integration_id == integration_id,
                MCPServer.id.in_(listed_mcp_server_ids),
            )
            .values(last_refreshed_at=func.now())
            .execution_options(synchronize_session="fetch")
        )
    db_session.flush()
    for action in existing_by_key.values():
        if action.id in stale:
            db_session.expunge(action)
        else:
            db_session.expire(action)


def mark_actions_unavailable__no_commit(
    integration_id: int,
    db_session: Session,
    *,
    mcp_server_id: int | None = None,
) -> None:
    """Chat stops offering the actions of the integration (only the tools of
    ``mcp_server_id``, when given) until a listing confirms them again. Their
    rows and references stay, and the servers count as not listed."""
    db_session.execute(
        update(IntegrationAction)
        .where(
            IntegrationAction.integration_id == integration_id,
            *(
                []
                if mcp_server_id is None
                else [IntegrationAction.mcp_server_id == mcp_server_id]
            ),
        )
        .values(available=False)
        .execution_options(synchronize_session="fetch")
    )
    db_session.execute(
        update(MCPServer)
        .where(
            MCPServer.integration_id == integration_id,
            *([] if mcp_server_id is None else [MCPServer.id == mcp_server_id]),
        )
        .values(last_refreshed_at=None)
        .execution_options(synchronize_session="fetch")
    )


def list_integrations_by_ids(
    integration_ids: Collection[int], db_session: Session
) -> list[Integration]:
    if not integration_ids:
        return []
    return list(
        db_session.scalars(
            select(Integration)
            .where(Integration.id.in_(integration_ids))
            .order_by(Integration.id)
        ).all()
    )


def lock_integration(integration_id: int, db_session: Session) -> Integration | None:
    return db_session.scalars(
        select(Integration).where(Integration.id == integration_id).with_for_update()
    ).one_or_none()


def insert_integration__no_commit(
    *,
    name: str,
    description: str | None,
    owner_user_id: UUID | None,
    installation_policy: PluginInstallationPolicy,
    auth_mode: IntegrationAuthMode,
    auth_method: IntegrationAuthMethod | None,
    credential_fields: list[dict[str, Any]] | None,
    header_template: dict[str, str] | None,
    external_app_id: int | None = None,
    tool_id: int | None = None,
    api_app_id: int | None = None,
    db_session: Session,
) -> Integration:
    """Insert an integration. With no API kind row id it is an MCP
    integration, and the caller adds its servers with
    ``create_mcp_server_row__no_commit``. The caller writes the document of
    an OpenAPI integration with ``write_openapi_document__no_commit``; a
    GraphQL app passes ``api_app_id``."""
    integration = Integration(
        kind=(
            IntegrationKind.API
            if external_app_id is not None
            or tool_id is not None
            or api_app_id is not None
            else IntegrationKind.MCP
        ),
        external_app_id=external_app_id,
        tool_id=tool_id,
        api_app_id=api_app_id,
        name=name,
        description=description,
        owner_user_id=owner_user_id,
        installation_policy=installation_policy,
        auth_mode=auth_mode,
        auth_method=auth_method,
        credential_fields=credential_fields,
        header_template=header_template,
    )
    db_session.add(integration)
    db_session.flush()
    return integration


def rename_kind_row__no_commit(
    integration: Integration, name: str, db_session: Session
) -> None:
    """The kind rows keep a copy of the name, which the Craft prompt shows.
    An MCP server keeps its own name: its product's, or the name it gave
    itself when it was added."""
    if integration.tool_id is not None:
        db_session.execute(
            update(Tool)
            .where(Tool.id == integration.tool_id)
            .values(name=name, display_name=name)
        )
    if integration.external_app_id is not None:
        db_session.execute(
            update(ExternalApp)
            .where(ExternalApp.id == integration.external_app_id)
            .values(name=name)
        )


def create_mcp_server_row__no_commit(
    *,
    integration_id: int,
    name: str,
    description: str | None,
    owner_email: str,
    server_url: str,
    transport: MCPTransport,
    sends_chat_file_ids: bool,
    db_session: Session,
    enabled: bool = True,
) -> MCPServer:
    """One server of an MCP integration. ``name`` names its tools for the
    model. ``owner`` is an old copy that the table requires."""
    server = MCPServer(
        integration_id=integration_id,
        enabled=enabled,
        owner=owner_email,
        name=name,
        description=description,
        server_url=server_url,
        transport=transport,
        sends_chat_file_ids=sends_chat_file_ids,
    )
    db_session.add(server)
    db_session.flush()
    return server


def create_openapi_tool_row__no_commit(
    *,
    name: str,
    description: str | None,
    user_id: UUID | None,
    openapi_spec: dict[str, Any],
    db_session: Session,
) -> Tool:
    tool = Tool(
        name=name,
        description=description,
        display_name=name,
        in_code_tool_id=None,
        openapi_schema=openapi_spec,
        custom_headers=[],
        user_id=user_id,
        passthrough_auth=False,
        enabled=True,
    )
    db_session.add(tool)
    db_session.flush()
    return tool


def write_openapi_document__no_commit(
    integration: Integration,
    document: str,
    spec: dict[str, Any],
    db_session: Session,
) -> None:
    """The one writer of an OpenAPI app's document. ``api_app`` stores the
    text as given; for one release the tool row also gets the parsed object
    in the shape the previous release reads, so a version rollback still
    finds it. Creates the ``api_app`` row on the
    first write."""
    tool = get_openapi_tool_for_integration(integration.id, db_session)
    if tool is None:
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "The OpenAPI schema is missing.")
    tool.openapi_schema = inline_path_parameters(spec)
    app = (
        db_session.get(ApiApp, integration.api_app_id)
        if integration.api_app_id is not None
        else None
    )
    if app is None:
        app = ApiApp(api_type=ApiAppType.REST)
        db_session.add(app)
    app.base_url = openapi_to_url(spec)
    app.openapi_document = document
    db_session.flush()
    integration.api_app_id = app.id


def create_graphql_app_row__no_commit(
    *, endpoint_url: str, graphql_schema: str, db_session: Session
) -> ApiApp:
    app = ApiApp(
        api_type=ApiAppType.GRAPHQL,
        base_url=endpoint_url,
        graphql_schema=graphql_schema,
    )
    db_session.add(app)
    db_session.flush()
    return app


def create_external_app_row__no_commit(
    *,
    name: str,
    app_type: ExternalAppType,
    upstream_url_patterns: list[str],
    auth_template: dict[str, str],
    db_session: Session,
) -> ExternalApp:
    """The kind row of a preset or custom app. Its URL patterns are the kind
    setting. The OAuth client holds the client and the host settings of a
    preset."""
    app = ExternalApp(
        name=name,
        app_type=app_type,
        upstream_url_patterns=upstream_url_patterns,
        auth_template=auth_template,
    )
    db_session.add(app)
    db_session.flush()
    return app


def upsert_oauth_client__no_commit(
    *,
    integration_id: int,
    provider_mode: IntegrationOAuthProviderMode,
    authorization_url: str | None,
    token_url: str | None,
    scopes: list[str] | None,
    additional_params: dict[str, str] | None,
    pkce: bool | None,
    client_id: str | None,
    client_secret: str | None | UnsetType,
    db_session: Session,
) -> IntegrationOAuthClient:
    """Write the OAuth client in the new format. An unset ``client_secret``
    keeps the stored one for the same client id. A new client id drops the
    secret and the registration of the old one: they never serve another
    client. A row in an old format keeps its client and registration."""
    oauth_client = db_session.get(IntegrationOAuthClient, integration_id)
    if oauth_client is None:
        oauth_client = IntegrationOAuthClient(
            integration_id=integration_id, provider_mode=provider_mode
        )
        db_session.add(oauth_client)
    stored = read_oauth_client(oauth_client)
    legacy = oauth_client.legacy_format is not None
    # Another source of the client, such as Onyx's own, drops the
    # registration of the old one.
    if oauth_client.provider_mode is not provider_mode:
        oauth_client.registration = None
    oauth_client.provider_mode = provider_mode
    oauth_client.authorization_url = authorization_url
    oauth_client.token_url = token_url
    oauth_client.scopes = scopes
    oauth_client.additional_params = additional_params
    oauth_client.pkce = pkce
    if client_id != stored.client_id:
        oauth_client.client_id = client_id  # ty: ignore[invalid-assignment]
        oauth_client.registration = None
    elif legacy:
        oauth_client.client_id = client_id  # ty: ignore[invalid-assignment]
        oauth_client.registration = stored.registration or None  # ty: ignore[invalid-assignment]
    if is_set(client_secret):
        oauth_client.client_secret = client_secret  # ty: ignore[invalid-assignment]
    elif client_id != stored.client_id:
        oauth_client.client_secret = None
    elif legacy:
        oauth_client.client_secret = stored.client_secret  # ty: ignore[invalid-assignment]
    oauth_client.legacy_format = None
    db_session.flush()
    return oauth_client


def delete_oauth_client__no_commit(integration_id: int, db_session: Session) -> None:
    db_session.execute(
        delete(IntegrationOAuthClient)
        .where(IntegrationOAuthClient.integration_id == integration_id)
        .execution_options(synchronize_session="fetch")
    )


def delete_integration__no_commit(
    integration: Integration, db_session: Session
) -> None:
    """Delete the integration and then its API kind row. The MCP servers,
    connections, actions, policies, OAuth client, group settings, user
    grants, choices and links go by cascade."""
    tool_id = integration.tool_id
    external_app_id = integration.external_app_id
    api_app_id = integration.api_app_id
    db_session.delete(integration)
    db_session.flush()
    tool = db_session.get(Tool, tool_id) if tool_id else None
    if tool is not None:
        db_session.delete(tool)
    app = db_session.get(ApiApp, api_app_id) if api_app_id else None
    if app is not None:
        db_session.delete(app)
    if external_app_id is not None:
        delete_external_app__no_commit(db_session, external_app_id)
    db_session.flush()


def set_policy_rows__no_commit(
    *,
    integration_id: int,
    user_id: UUID | None,
    values: Mapping[int | None, IntegrationActionPolicyValue | None],
    db_session: Session,
) -> None:
    """Write the admin rows (``user_id`` None) or the rows of one user, by
    action id. None as a value deletes the row. The None action is the
    default row."""
    owner = (
        IntegrationActionPolicy.user_id.is_(None)
        if user_id is None
        else IntegrationActionPolicy.user_id == user_id
    )
    stored = {
        row.action_id: row
        for row in db_session.scalars(
            select(IntegrationActionPolicy).where(
                IntegrationActionPolicy.integration_id == integration_id, owner
            )
        ).all()
    }
    for action_id, value in values.items():
        row = stored.get(action_id)
        if value is None:
            if row is not None:
                db_session.delete(row)
        elif row is None:
            db_session.add(
                IntegrationActionPolicy(
                    integration_id=integration_id,
                    action_id=action_id,
                    user_id=user_id,
                    policy=value,
                )
            )
        elif row.policy != value:
            row.policy = value
    db_session.flush()
