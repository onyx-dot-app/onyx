from typing import Type
from uuid import UUID

from pydantic import JsonValue
from sqlalchemy import Select, and_, func, or_, select, type_coerce, union_all
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Session
from sqlalchemy.sql.elements import ColumnElement

from onyx.context.search.models import PersonaSearchInfo
from onyx.db.enums import MCPServerStatus
from onyx.db.integration_policy import list_persona_link_settings
from onyx.db.models import (
    ChatMessage,
    MCPServer,
    Persona,
    Tool,
    ToolCall,
)
from onyx.tools.built_in_tools import BUILT_IN_TOOL_TYPES
from onyx.tools.models import (
    IntegrationLinkConfiguration,
    PersonaToolConfiguration,
    ToolConfiguration,
)
from onyx.tools.tool_implementations.code_mode.models import CodeModeExecutionResult


def capture_persona_tool_configuration(
    persona: Persona, db_session: Session
) -> PersonaToolConfiguration:
    """Copies built-in tools and integration links; the caller owns the session."""
    return PersonaToolConfiguration(
        persona_id=persona.id,
        persona_name=persona.name,
        tools=[
            ToolConfiguration.model_validate(tool)
            for tool in persona.tools
            if tool.in_code_tool_id is not None
        ],
        integration_links=[
            IntegrationLinkConfiguration(
                integration_id=integration_id, action_settings=settings
            )
            for integration_id, settings in list_persona_link_settings(
                db_session, persona.id
            ).items()
        ],
        search=PersonaSearchInfo(
            document_set_names=[item.name for item in persona.document_sets],
            search_start_date=persona.search_start_date,
            attached_document_ids=[item.id for item in persona.attached_documents],
            hierarchy_node_ids=[item.id for item in persona.hierarchy_nodes],
        ),
    )


def _openapi_tool_clause() -> ColumnElement[bool]:
    return and_(
        func.jsonb_typeof(Tool.openapi_schema) == "object",
        Tool.in_code_tool_id.is_(None),
        Tool.mcp_server_id.is_(None),
    )


def get_tools(
    db_session: Session,
    *,
    only_enabled: bool = False,
    only_connected_mcp: bool = False,
    only_openapi: bool = False,
) -> list[Tool]:
    query = select(Tool)

    if only_connected_mcp:
        # Keep tools that either:
        # 1. Don't have an MCP server (mcp_server_id IS NULL) - Non-MCP tools
        # 2. Have an MCP server that is connected - Connected MCP tools
        query = query.outerjoin(MCPServer, Tool.mcp_server_id == MCPServer.id).where(
            or_(
                Tool.mcp_server_id.is_(None),  # Non-MCP tools (built-in, custom)
                MCPServer.status == MCPServerStatus.CONNECTED,  # MCP tools connected
            )
        )

    if only_enabled:
        query = query.where(or_(Tool.enabled.is_(True), _openapi_tool_clause()))

    if only_openapi:
        query = query.where(_openapi_tool_clause())

    return list(db_session.scalars(query).all())


def get_tools_by_ids(tool_ids: list[int], db_session: Session) -> list[Tool]:
    if not tool_ids:
        return []
    stmt = select(Tool).where(Tool.id.in_(tool_ids))
    return list(db_session.scalars(stmt).all())


def get_builtin_tool(
    db_session: Session,
    tool_type: Type[BUILT_IN_TOOL_TYPES],
) -> Tool:
    """
    Retrieves a built-in tool from the database based on the tool type.
    """
    # local import to avoid circular import. DB layer should not depend on tools layer.
    from onyx.tools.built_in_tools import BUILT_IN_TOOL_MAP

    tool_id = next(
        (
            in_code_tool_id
            for in_code_tool_id, tool_cls in BUILT_IN_TOOL_MAP.items()
            if tool_cls.__name__ == tool_type.__name__
        ),
        None,
    )

    if not tool_id:
        raise RuntimeError(
            f"Tool type {tool_type.__name__} not found in the BUILT_IN_TOOLS list."
        )

    db_tool = db_session.execute(
        select(Tool).where(Tool.in_code_tool_id == tool_id)
    ).scalar_one_or_none()

    if not db_tool:
        raise RuntimeError(f"Tool type {tool_type.__name__} not found in the database.")

    return db_tool


def add_tool__no_commit(tool: Tool, db_session: Session) -> None:
    """Add a newly built tool row as is, without a flush."""
    db_session.add(tool)


def _program_calls(path: str, **values: JsonValue) -> list[Select[tuple[JsonValue]]]:
    """The values at `path` under each call of a saved code mode program, in
    the observation's window and in its closing record."""
    result = type_coerce(ToolCall.result, JSONB)
    variables = func.jsonb_build_object(
        *(part for name, value in values.items() for part in (name, value))
    )
    return [
        select(
            func.jsonb_path_query(
                result, f"$.details{window}.calls[*]{path}", variables
            )
        ).where(
            result["details"]["type"].astext
            == CodeModeExecutionResult.model_fields["type"].default
        )
        for window in ("", ".closing")
    ]


def list_saved_call_arguments(
    db_session: Session, chat_session_id: UUID, tool_name: str
) -> list[dict[str, JsonValue]]:
    """The arguments of the chat's saved calls of ``tool_name`` that did not
    fail: the model's own calls and the calls of its code mode programs. The
    database selects only the arguments."""
    result = type_coerce(ToolCall.result, JSONB)
    # Through the indexed response of each call.
    in_chat = ToolCall.parent_chat_message_id.in_(
        select(ChatMessage.id).where(ChatMessage.chat_session_id == chat_session_id)
    )
    direct = select(ToolCall.tool_call_arguments).where(
        in_chat,
        result["tool_name"].astext == tool_name,
        result["is_error"].as_boolean().is_not(True),
    )
    nested = [
        query.where(in_chat)
        for query in _program_calls(
            ' ? (@.tool_name == $name && @.state == "ok").arguments', name=tool_name
        )
    ]
    return [
        arguments
        for arguments in db_session.scalars(union_all(direct, *nested))
        if isinstance(arguments, dict)
    ]


def list_connect_card_names(db_session: Session, response_id: int) -> list[str]:
    """The names of the apps on the connect cards that the response's calls
    showed (`CONNECTION_OFFER_RESPONSE_TYPE`), its programs' calls included."""
    result = type_coerce(ToolCall.result, JSONB)
    offered = ' ? (@.response_type == "connection_offer").tool_result.apps[*].name'
    in_response = ToolCall.parent_chat_message_id == response_id
    direct = select(func.jsonb_path_query(result, f"$.details{offered}")).where(
        in_response
    )
    nested = [
        query.where(in_response) for query in _program_calls(f".details{offered}")
    ]
    return list(
        dict.fromkeys(
            name
            for name in db_session.scalars(union_all(direct, *nested))
            if isinstance(name, str)
        )
    )
