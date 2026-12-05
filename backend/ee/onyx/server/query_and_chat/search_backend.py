"""Onyx Search UI backend (/api/search/send-search-message et al.).

These endpoints power the "Onyx Search" UI.  They call search_pipeline()
directly with optional LLM query expansion and document selection.  Supports
streaming (SSE) and search history.

For the Search API that runs the full SearchTool.run() pipeline (the same
multi-stage retrieval used by chat mode), see
onyx/server/features/search/api.py (POST /api/search).
"""

from collections.abc import Callable, Generator

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

from ee.onyx.db.search import fetch_search_queries_for_user
from ee.onyx.search.process_search_query import (
    gather_search_stream,
    stream_search_query,
)
from ee.onyx.secondary_llm_flows.search_flow_classification import (
    classify_is_search_flow,
)
from ee.onyx.server.query_and_chat.models import (
    SearchFlowClassificationRequest,
    SearchFlowClassificationResponse,
    SearchFullResponse,
    SearchHistoryResponse,
    SearchQueryResponse,
    SendSearchQueryRequest,
)
from ee.onyx.server.query_and_chat.streaming_models import SearchErrorPacket
from onyx.auth.permissions import require_permission
from onyx.configs.app_configs import ONYX_SEARCH_UI_USES_OPENSEARCH_KEYWORD_SEARCH
from onyx.configs.constants import PUBLIC_API_TAGS
from onyx.db.engine.sql_engine import get_session, get_session_with_current_tenant
from onyx.db.enums import Permission
from onyx.db.models import User
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.llm.factory import get_default_llm, get_search_selection_llm
from onyx.llm.interfaces import LLM
from onyx.server.query_and_chat.token_limit import check_token_rate_limits
from onyx.server.usage_limits import check_llm_cost_limit_for_provider
from onyx.server.utils import get_json_line
from onyx.server.utils_vector_db import require_vector_db
from onyx.utils.audit import actor_from_user
from onyx.utils.logger import setup_logger
from shared_configs.contextvars import get_current_tenant_id

logger = setup_logger()

router = APIRouter(prefix="/search")


@router.post("/search-flow-classification", tags=PUBLIC_API_TAGS)
def search_flow_classification(
    request: SearchFlowClassificationRequest,
    _: User = Depends(require_permission(Permission.READ_SEARCH)),
) -> SearchFlowClassificationResponse:
    """
    Classify whether a query should be answered by search or by chat.

    Queries longer than 200 characters are classified as a chat flow without an
    LLM call. A failed classification falls back to ``is_search_flow: false``
    rather than raising.
    """
    query = request.user_query
    # This is a heuristic that if the user is typing a lot of text, it's unlikely they're looking for some specific document
    # Most likely something needs to be done with the text included so we'll just classify it as a chat flow
    if len(query) > 200:
        return SearchFlowClassificationResponse(is_search_flow=False)

    llm = get_default_llm()

    # A short session: the classification LLM call holds no connection.
    with get_session_with_current_tenant() as db_session:
        check_llm_cost_limit_for_provider(
            db_session=db_session,
            tenant_id=get_current_tenant_id(),
            llm_provider_api_key=llm.config.api_key,
            provider=llm.config.model_provider,
            custom_config=llm.config.custom_config,
        )

    try:
        is_search_flow = classify_is_search_flow(query=query, llm=llm)
    except Exception as e:
        logger.exception(
            "Search flow classification failed; defaulting to chat flow",
            exc_info=e,
        )
        is_search_flow = False

    return SearchFlowClassificationResponse(is_search_flow=is_search_flow)


# NOTE: This endpoint is used for the core flow of the Onyx application, any
# changes to it should be reviewed and approved by an experienced team member.
# It is very important to 1. avoid bloat and 2. that this remains backwards
# compatible across versions.
@router.post(
    "/send-search-message",
    response_model=SearchFullResponse,  # no-response-model: allow the handler also returns a Response, so the annotation is a union
    dependencies=[Depends(require_vector_db)],
    tags=PUBLIC_API_TAGS,
    responses={
        200: {
            "description": (
                "If `stream=true`, returns `text/event-stream`.\n"
                "If `stream=false` (the default), returns `application/json` "
                "(SearchFullResponse)."
            ),
            "content": {
                "text/event-stream": {
                    "schema": {"type": "string"},
                    "examples": {
                        "stream": {
                            "summary": "Stream of NDJSON search packets",
                            "value": "string",
                        }
                    },
                },
            },
        }
    },
)
def handle_send_search_message(
    request: SendSearchQueryRequest,
    user: User = Depends(require_permission(Permission.READ_SEARCH)),
) -> StreamingResponse | SearchFullResponse:
    """
    Executes a search query with optional streaming.

    If hybrid_alpha is unset and ONYX_SEARCH_UI_USES_OPENSEARCH_KEYWORD_SEARCH
    is True, executes pure keyword search.

    Returns:
        StreamingResponse with SSE if stream=True, otherwise SearchFullResponse.
    """
    logger.debug("Received search query: %s", request.search_query)

    if request.hybrid_alpha is None and ONYX_SEARCH_UI_USES_OPENSEARCH_KEYWORD_SEARCH:
        request.hybrid_alpha = 0.0

    # Query expansion and LLM doc selection spend tokens, so the chat budgets apply.
    primary_llm: LLM | None = None
    selection_llm_factory: Callable[[], LLM] | None = None
    run_selection = (request.num_docs_fed_to_llm_selection or 0) >= 1
    if request.run_query_expansion or run_selection:
        check_token_rate_limits(user)
        primary_llm = get_default_llm()
    # Each check uses a short session: the search's LLM, embedding and index
    # calls hold no database connection.
    if request.run_query_expansion and primary_llm is not None:
        with get_session_with_current_tenant() as db_session:
            check_llm_cost_limit_for_provider(
                db_session=db_session,
                tenant_id=get_current_tenant_id(),
                llm_provider_api_key=primary_llm.config.api_key,
                provider=primary_llm.config.model_provider,
                custom_config=primary_llm.config.custom_config,
            )
    if run_selection and primary_llm is not None:
        selection_fallback = primary_llm

        def resolve_selection_llm() -> LLM:
            selection_llm = get_search_selection_llm(fallback=selection_fallback)
            if selection_llm is selection_fallback and not request.run_query_expansion:
                with get_session_with_current_tenant() as db_session:
                    check_llm_cost_limit_for_provider(
                        db_session=db_session,
                        tenant_id=get_current_tenant_id(),
                        llm_provider_api_key=selection_llm.config.api_key,
                        provider=selection_llm.config.model_provider,
                        custom_config=selection_llm.config.custom_config,
                    )
            return selection_llm

        selection_llm_factory = resolve_selection_llm

    # Non-streaming path
    if not request.stream:
        try:
            packets = stream_search_query(
                request,
                user,
                primary_llm=primary_llm,
                selection_llm_factory=selection_llm_factory,
            )
            return gather_search_stream(packets)
        except NotImplementedError as e:
            return SearchFullResponse(
                all_executed_queries=[],
                search_docs=[],
                error=str(e),
            )

    # Streaming path. The body can run after the request context ends, so
    # build the audit actor now.
    audit_actor = actor_from_user(user)

    def stream_generator() -> Generator[str, None, None]:
        try:
            for packet in stream_search_query(
                request,
                user,
                primary_llm=primary_llm,
                selection_llm_factory=selection_llm_factory,
                audit_actor=audit_actor,
            ):
                yield get_json_line(packet.model_dump())
        except NotImplementedError as e:
            yield get_json_line(SearchErrorPacket(error=str(e)).model_dump())
        except OnyxError as e:
            yield get_json_line(SearchErrorPacket(error=e.detail).model_dump())
        except HTTPException:
            raise
        except Exception as e:
            logger.exception("Error in search streaming")
            yield get_json_line(SearchErrorPacket(error=str(e)).model_dump())

    return StreamingResponse(stream_generator(), media_type="text/event-stream")


@router.get("/search-history", tags=PUBLIC_API_TAGS)
def get_search_history(
    limit: int = 100,
    filter_days: int | None = None,
    user: User = Depends(require_permission(Permission.READ_SEARCH)),
    db_session: Session = Depends(get_session),
) -> SearchHistoryResponse:
    """
    Fetch past search queries for the authenticated user.

    Args:
        limit: Maximum number of queries to return (default 100)
        filter_days: Only return queries from the last N days (optional)

    Returns:
        SearchHistoryResponse with list of search queries, ordered by most recent first.
    """
    # Validate limit
    if limit <= 0:
        raise OnyxError(OnyxErrorCode.BAD_REQUEST, "limit must be greater than 0")
    if limit > 1000:
        raise OnyxError(OnyxErrorCode.BAD_REQUEST, "limit must be at most 1000")

    # Validate filter_days
    if filter_days is not None and filter_days <= 0:
        raise OnyxError(OnyxErrorCode.BAD_REQUEST, "filter_days must be greater than 0")

    search_queries = fetch_search_queries_for_user(
        db_session=db_session,
        user_id=user.id,
        filter_days=filter_days,
        limit=limit,
    )

    return SearchHistoryResponse(
        search_queries=[
            SearchQueryResponse(
                query=sq.query,
                query_expansions=sq.query_expansions,
                created_at=sq.created_at,
            )
            for sq in search_queries
        ]
    )
