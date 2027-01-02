"""Search API endpoints (POST /api/search and POST /api/search/raw).

/search runs SearchTool.search, the same multi-stage search as chat, and
returns ranked results with no LLM answer.
/search/raw runs the same retrieval with no LLM step, for callers that rank
results themselves.

Intended for programmatic consumers (onyx-cli, Craft sandbox, integrations).

Not the same as the Onyx Search UI backend at /api/search/send-search-message
(ee/onyx/server/query_and_chat/search_backend.py), which calls search_pipeline()
directly — a lighter-weight flow with optional query expansion.
"""

import json
from functools import partial
from typing import cast

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from onyx.agents.tools import CancellationSignal, ToolInvocation
from onyx.auth.permissions import (
    has_global_permission,
    require_permission,
)
from onyx.configs.chat_configs import DISABLE_POSTGRES_QUERY_TOOL
from onyx.configs.constants import PUBLIC_API_TAGS, MessageType
from onyx.context.search.models import (
    BaseFilters,
    PersonaSearchInfo,
    SearchDocsResponse,
    TimeRange,
)
from onyx.db.engine.sql_engine import get_session, get_session_with_current_tenant
from onyx.db.enums import Permission
from onyx.db.llm import (
    can_user_access_llm_provider,
    fetch_existing_llm_provider,
    fetch_user_group_ids,
)
from onyx.db.model_configuration import (
    fetch_model_configuration_by_provider_id_and_name,
)
from onyx.db.models import Persona, User
from onyx.db.persona import get_persona_by_id
from onyx.db.search_settings import get_current_search_settings
from onyx.db.tools import get_tools
from onyx.db.user_preferences import fetch_user_preferences
from onyx.document_index.factory import get_default_document_index
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.llm.cancellation import AgentCancelled, cancellation_scope
from onyx.llm.exceptions import ClassifiedLLMError
from onyx.llm.factory import (
    get_default_llm,
    get_llm_for_persona,
    get_search_selection_llm,
    llm_from_provider,
)
from onyx.llm.models import ToolResult
from onyx.server.api_key_usage import check_api_key_usage
from onyx.server.features.search.models import (
    BaseSearchRequest,
    PostgresQueryRequest,
    PostgresQueryResponse,
    RawSearchRequest,
    SearchRequest,
    SearchResponse,
    SearchResult,
)
from onyx.server.manage.llm.models import LLMProviderView
from onyx.server.query_and_chat.token_limit import (
    check_model_spend_limits,
    check_token_rate_limits,
)
from onyx.server.settings.store import load_settings
from onyx.server.usage_limits import (
    check_llm_cost_limit_for_provider,
    is_onyx_managed_provider,
)
from onyx.server.utils import client_left_signal
from onyx.server.utils_vector_db import require_vector_db
from onyx.tools.constants import SEARCH_TOOL_ID
from onyx.tools.models import ChatMinimalTextMessage, ToolContext
from onyx.tools.tool_implementations.postgres.postgres_tool import PostgresTool
from onyx.tools.tool_implementations.postgres.scope import build_document_scope
from onyx.tools.tool_implementations.search.search_tool import SearchTool
from onyx.tracing.framework.create import (
    SearchTraceMetadata,
    function_span,
    trace,
)
from onyx.tracing.framework.spans import SpanError
from onyx.utils.audit import (
    AuditAction,
    AuditOutcome,
    actor_from_user,
    document_id_fields,
    emit_audit_event,
)
from onyx.utils.fleet_query_telemetry import QueryMode, telemetry_query
from shared_configs.contextvars import get_current_tenant_id

router = APIRouter(prefix="/search")


@router.post(
    "",
    # Budgets run before check_api_key_usage so rejected calls aren't counted.
    dependencies=[
        Depends(require_vector_db),
        Depends(check_token_rate_limits),
        Depends(check_api_key_usage),
    ],
    tags=PUBLIC_API_TAGS,
)
@telemetry_query(mode=QueryMode.SEARCH)
def search(
    request: SearchRequest,
    user: User = Depends(require_permission(Permission.READ_SEARCH)),
    client_left: CancellationSignal = Depends(client_left_signal),
) -> SearchResponse:
    """
    Search the Onyx index and get back ranked document sections.

    Runs the same multi-stage retrieval as the Search action in chat — query
    expansion, hybrid retrieval, reranking and section merging — and returns the
    ranked sections without generating an answer. Results are ordered most
    relevant first and are always filtered by the calling user's document
    permissions. For results with no LLM calls, use `POST /search/raw`.
    """
    # Read the setup data in a short session. Search runs LLM, embedding and
    # index calls that can take minutes, and must not hold a transaction open
    # while they run. SearchTool opens its own short sessions.
    with get_session_with_current_tenant() as db_session:
        persona, persona_search_info = _load_persona(
            request.persona_id, user, db_session
        )

        if request.provider:
            provider_model = fetch_existing_llm_provider(
                request.provider, db_session, include_model_configurations=False
            )
            if not provider_model:
                raise OnyxError(
                    OnyxErrorCode.NOT_FOUND,
                    f"LLM provider '{request.provider}' not found",
                )
            user_group_ids = fetch_user_group_ids(db_session, user)
            if not can_user_access_llm_provider(
                provider_model,
                user_group_ids,
                persona,
                has_global_permission(user, Permission.MANAGE_LLMS),
            ):
                raise OnyxError(OnyxErrorCode.UNAUTHORIZED)

            model_name = cast(str, request.model)
            model_config = fetch_model_configuration_by_provider_id_and_name(
                db_session, provider_model.id, model_name
            )
            llm = llm_from_provider(
                model_name=model_name,
                llm_provider=LLMProviderView.from_model(
                    provider_model,
                    model_configurations=[model_config] if model_config else [],
                ),
            )
        elif persona is not None:
            llm = get_llm_for_persona(
                persona, user, fetch_user_preferences(user, db_session).chat_defaults
            )
        else:
            llm = get_default_llm()

        auto_detect_filters = load_settings().auto_detect_search_filters is not False
        primary_provider_checked = (
            bool(request.provider)
            or not request.skip_query_expansion
            or auto_detect_filters
        )
        if primary_provider_checked:
            check_llm_cost_limit_for_provider(
                db_session=db_session,
                tenant_id=get_current_tenant_id(),
                llm_provider_api_key=llm.config.api_key,
                provider=llm.config.model_provider,
                custom_config=llm.config.custom_config,
            )
            check_model_spend_limits(user, llm.config.model_configuration_id)

        search_tool = SearchTool(
            tool_id=_search_tool_id(db_session),
            user=user,
            persona_search_info=persona_search_info,
            llm=llm,
            selection_llm_factory=(
                partial(get_search_selection_llm, fallback=llm)
                if not request.provider
                else None
            ),
            # A named model selects the sections itself.
            use_decision_model=not request.provider,
            primary_llm_cost_checked=primary_provider_checked,
            document_index=get_default_document_index(
                get_current_search_settings(db_session), None
            ),
            user_selected_filters=_base_filters(request),
            project_id_filter=None,
            persona_id_filter=None,
            slack_context=None,
            enable_slack_search=True,
            include_link=True,
            auto_detect_filters=auto_detect_filters,
        )
    try:
        with cancellation_scope(client_left):
            return _run_search(
                search_tool,
                request,
                user,
                trace_name="search_api",
                message_history=request.message_history,
                context=ToolContext(
                    skip_search_query_expansion=request.skip_query_expansion
                ),
            )
    except AgentCancelled as e:
        raise OnyxError(
            OnyxErrorCode.CLIENT_CLOSED_REQUEST, "The client left during the search."
        ) from e


@router.post(
    "/raw",
    # Raw search spends no LLM tokens, so no token budget applies.
    dependencies=[Depends(require_vector_db), Depends(check_api_key_usage)],
    tags=PUBLIC_API_TAGS,
)
@telemetry_query(mode=QueryMode.SEARCH)
def raw_search(
    request: RawSearchRequest,
    user: User = Depends(require_permission(Permission.READ_SEARCH)),
) -> SearchResponse:
    """
    Search the Onyx index with no LLM calls and get back document sections.

    Runs hybrid retrieval on the query as written, with no query expansion,
    filter detection, federated Slack search or LLM document selection. Returns
    up to 10 sections in retrieval order, each with up to `context_chunks`
    neighboring chunks on each side. Results are always filtered by the calling
    user's document permissions.
    """
    # Retrieval can be slow: close the setup session before it starts.
    with get_session_with_current_tenant() as db_session:
        _, persona_search_info = _load_persona(request.persona_id, user, db_session)
        search_tool = SearchTool(
            tool_id=_search_tool_id(db_session),
            user=user,
            persona_search_info=persona_search_info,
            # SearchTool needs a model object, but retrieval-only never calls it.
            llm=get_default_llm(),
            primary_llm_cost_checked=False,
            document_index=get_default_document_index(
                get_current_search_settings(db_session), None
            ),
            user_selected_filters=_base_filters(request),
            project_id_filter=None,
            persona_id_filter=None,
            slack_context=None,
            enable_slack_search=False,
            include_link=True,
            auto_detect_filters=False,
            retrieval_only=True,
            retrieval_context_chunks=request.context_chunks,
        )
    return _run_search(
        search_tool,
        request,
        user,
        trace_name="raw_search_api",
        message_history=None,
        context=ToolContext(),
    )


@router.post(
    "/postgres-query",
    # Runs no LLM, so no token budget applies.
    dependencies=[Depends(check_api_key_usage)],
    tags=PUBLIC_API_TAGS,
)
def postgres_query(
    request: PostgresQueryRequest,
    user: User = Depends(require_permission(Permission.READ_SEARCH)),
    db_session: Session = Depends(get_session),
) -> PostgresQueryResponse:
    """
    Run one `postgres_query` call: exact counts and listings over the metadata
    of the documents the caller can access. `arguments` are the chat tool's
    arguments, such as `{"table": "document", "source_type": ["jira"],
    "count": true}`. With `persona_id`, queries stay inside that agent's
    knowledge, as for search.
    """
    if DISABLE_POSTGRES_QUERY_TOOL:
        raise OnyxError(OnyxErrorCode.FEATURE_DISABLED, "postgres_query is turned off.")
    _, persona_search_info = _load_persona(request.persona_id, user, db_session)
    tool = PostgresTool(
        user=user,
        scope=build_document_scope(
            persona_search_info,
            user_selected_filters=None,
            project_id_filter=None,
            persona_id_filter=None,
        ),
    )
    outcome = tool.run(
        ToolInvocation(
            call_id="postgres-query-api",
            arguments=request.arguments,
            cancellation=CancellationSignal(),
            update=lambda _: None,
        ),
        ToolContext(),
    )
    # The tool never pauses for input or child runs.
    if not isinstance(outcome, ToolResult):
        raise OnyxError(OnyxErrorCode.INTERNAL_ERROR, "postgres_query did not finish.")
    return PostgresQueryResponse(result=outcome.content, is_error=outcome.is_error)


def _load_persona(
    persona_id: int | None, user: User, db_session: Session
) -> tuple[Persona | None, PersonaSearchInfo]:
    if persona_id is None:
        return None, PersonaSearchInfo(
            document_set_names=[],
            search_start_date=None,
            attached_document_ids=[],
            hierarchy_node_ids=[],
        )
    try:
        persona = get_persona_by_id(
            persona_id=persona_id,
            user=user,
            db_session=db_session,
            is_for_edit=False,
        )
    except ValueError:
        raise OnyxError(OnyxErrorCode.PERSONA_NOT_FOUND)
    return persona, PersonaSearchInfo(
        document_set_names=[ds.name for ds in persona.document_sets],
        search_start_date=persona.search_start_date,
        attached_document_ids=[doc.id for doc in persona.attached_documents],
        hierarchy_node_ids=[node.id for node in persona.hierarchy_nodes],
    )


def _base_filters(request: BaseSearchRequest) -> BaseFilters:
    # The public time_cutoff maps onto the internal updated_at_range lower
    # bound. TimeRange coerces naive bounds to UTC.
    return BaseFilters(
        source_type=request.sources,
        document_set=request.document_sets,
        updated_at_range=(
            TimeRange(start=request.time_cutoff)
            if request.time_cutoff is not None
            else None
        ),
        tags=request.tags,
    )


def _indexed_document_ids(details: SearchDocsResponse) -> dict[int, str]:
    """Citation number to document id, for the documents in the index.

    Federated hits (live Slack search) are not in the index, so they get no
    id that the document content route could read.
    """
    federated = {doc.document_id for doc in details.search_docs if doc.is_federated}
    return {
        citation: document_id
        for citation, document_id in details.citation_mapping.items()
        if document_id not in federated
    }


def _search_tool_id(db_session: Session) -> int:
    tool_id = next(
        (
            tool.id
            for tool in get_tools(db_session)
            if tool.in_code_tool_id == SEARCH_TOOL_ID
        ),
        None,
    )
    if tool_id is None:
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "Search tool not found in database")
    return tool_id


def _run_search(
    search_tool: SearchTool,
    request: BaseSearchRequest,
    user: User,
    trace_name: str,
    message_history: list[ChatMinimalTextMessage] | None,
    context: ToolContext,
) -> SearchResponse:
    # These endpoints call search directly, so they open their own trace and tool span.
    with (
        trace(
            trace_name,
            metadata=SearchTraceMetadata(
                user_id=str(user.id),
                persona_id=request.persona_id,
            ).model_dump(),
        ),
        function_span(SearchTool.NAME) as tool_span,
    ):
        tool_span.span_data.input = request.query
        try:
            tool_response = search_tool.search(
                [request.query],
                original_query=request.query,
                message_history=message_history
                or [
                    ChatMinimalTextMessage(
                        message=request.query, message_type=MessageType.USER
                    )
                ],
                context=context,
            )
        except Exception as e:
            # Type only: provider errors can carry credentials, and nothing
            # redacts them on this path.
            tool_span.set_error(
                SpanError(message=f"{type(e).__name__}: search failed", data=None)
            )
            if isinstance(e, ClassifiedLLMError) and e.error_code == "AUTH_ERROR":
                config = search_tool.llm.config
                if is_onyx_managed_provider(
                    provider=config.model_provider,
                    api_key=config.api_key,
                    custom_config=config.custom_config,
                ):
                    raise OnyxError(
                        OnyxErrorCode.LLM_PROVIDER_ERROR,
                        "The model provider rejected the credentials managed by Onyx.",
                    ) from e
                raise OnyxError(
                    OnyxErrorCode.CREDENTIAL_INVALID,
                    "The model provider rejected its credentials. Check the API key "
                    "or other credentials in the model provider settings.",
                ) from e
            raise
        tool_span.span_data.output = tool_response.text

    details = tool_response.details
    emit_audit_event(
        AuditAction.SEARCH_QUERY,
        AuditOutcome.SUCCESS,
        actor=actor_from_user(user),
        extra={
            "api": trace_name,
            "persona_id": request.persona_id,
            **document_id_fields(
                "retrieved_document_ids",
                (
                    doc.document_id
                    for doc in (
                        details.search_docs
                        if isinstance(details, SearchDocsResponse)
                        else []
                    )
                ),
            ),
        },
        query_text=request.query,
    )

    llm_facing_text = tool_response.text
    entries = json.loads(llm_facing_text)["results"] if llm_facing_text else []
    indexed_ids = (
        _indexed_document_ids(details)
        if isinstance(details, SearchDocsResponse)
        else {}
    )
    return SearchResponse(
        results=[
            SearchResult(
                citation_id=entry["document"],
                document_id=indexed_ids.get(entry["document"]),
                title=entry["title"],
                content=entry["content"],
                link=entry.get("url"),
                source_type=entry["source_type"],
                updated_at=entry.get("updated_at"),
                metadata=json.loads(entry["metadata"])
                if entry.get("metadata")
                else None,
            )
            for entry in entries
        ],
    )
