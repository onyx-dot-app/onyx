from collections.abc import Callable, Generator
from functools import partial

from ee.onyx.db.search import create_search_query
from ee.onyx.secondary_llm_flows.query_expansion import expand_keywords
from ee.onyx.server.query_and_chat.models import (
    SearchDocWithContent,
    SearchFullResponse,
    SendSearchQueryRequest,
)
from ee.onyx.server.query_and_chat.streaming_models import (
    LLMSelectedDocsPacket,
    SearchDocsPacket,
    SearchErrorPacket,
    SearchQueriesPacket,
)
from onyx.context.search.forced_document_set import get_forced_document_set_names
from onyx.context.search.models import (
    BaseFilters,
    ChunkSearchRequest,
    InferenceChunk,
    InferenceSection,
    UserAccessFilters,
)
from onyx.context.search.pipeline import merge_individual_chunks, search_pipeline
from onyx.context.search.preprocessing.access_filters import (
    build_access_filters_for_user,
)
from onyx.context.search.utils import populate_file_ids_on_sections
from onyx.db.document_set import require_document_set_access
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.models import User
from onyx.db.search_settings import get_current_search_settings
from onyx.document_index.factory import get_default_document_index
from onyx.document_index.interfaces import DocumentIndex
from onyx.federated_connectors.federated_retrieval import (
    FederatedRetrievalInfo,
    get_federated_retrieval_functions,
)
from onyx.llm.factory import (
    get_default_llm,
    get_search_selection_decision_client,
    get_search_selection_llm,
)
from onyx.llm.interfaces import LLM
from onyx.natural_language_processing.search_nlp_models import EmbeddingModel
from onyx.secondary_llm_flows.decision_rerank_expansion import (
    MAX_DECISION_QUESTIONS,
    rank_sections_listwise,
)
from onyx.secondary_llm_flows.document_filter import (
    select_sections_for_expansion,
    uses_another_model,
)
from onyx.server.usage_limits import check_llm_cost_limit_for_provider
from onyx.tools.tool_implementations.search.search_utils import (
    weighted_reciprocal_rank_fusion,
)
from onyx.utils.audit import (
    AuditAction,
    AuditActor,
    AuditOutcome,
    actor_from_user,
    document_id_fields,
    emit_audit_event,
)
from onyx.utils.fleet_query_telemetry import QueryMode, telemetry_query
from onyx.utils.logger import setup_logger
from onyx.utils.threadpool_concurrency import run_functions_tuples_in_parallel
from shared_configs.configs import MODEL_SERVER_HOST, MODEL_SERVER_PORT
from shared_configs.contextvars import get_current_tenant_id

logger = setup_logger()


# This is just a heuristic that also happens to work well for the UI/UX
# Users would not find it useful to see a huge list of suggested docs
# but more than 1 is also likely good as many questions may target more than 1 doc.
TARGET_NUM_SECTIONS_FOR_LLM_SELECTION = 3


def _run_single_search(
    query: str,
    filters: BaseFilters | None,
    document_index: DocumentIndex,
    user: User,
    acl_filters: UserAccessFilters,
    embedding_model: EmbeddingModel | None,
    federated_retrieval_infos: list[FederatedRetrievalInfo],
    forced_document_set: list[str] | None,
    num_hits: int | None = None,
    hybrid_alpha: float | None = None,
) -> list[InferenceChunk]:
    """Execute a single search query and return chunks. Uses only the
    prefetched access data, so it holds no database session."""
    chunk_search_request = ChunkSearchRequest(
        query=query,
        user_selected_filters=filters,
        limit=num_hits,
        hybrid_alpha=hybrid_alpha,
    )

    return search_pipeline(
        chunk_search_request=chunk_search_request,
        document_index=document_index,
        user=user,
        persona_search_info=None,
        acl_filters=acl_filters,
        embedding_model=embedding_model,
        prefetched_federated_retrieval_infos=federated_retrieval_infos,
        # Search UI is the only surface that enforces FORCED_DOCUMENT_SET_NAMES.
        forced_document_set=forced_document_set,
    )


def _select_with_decision_model(
    sections: list[InferenceSection], user_query: str
) -> list[InferenceSection] | None:
    """The top sections by the decision-only Search Selection model's ranking,
    or None when that model is unset, can chat, or fails."""
    try:
        client = get_search_selection_decision_client()
        if client is None:
            return None
        pool = sections[:MAX_DECISION_QUESTIONS]
        scores = rank_sections_listwise(pool, user_query, client)
    except Exception:
        logger.warning(
            "Decision-model selection failed, using LLM selection", exc_info=True
        )
        return None
    # A stable sort keeps retrieval order among equal probabilities.
    ranked = sorted(zip(pool, scores, strict=True), key=lambda item: -item[1])
    return [section for section, _ in ranked[:TARGET_NUM_SECTIONS_FOR_LLM_SELECTION]]


def _within_cost_limit(llm: LLM) -> LLM:
    with get_session_with_current_tenant() as db_session:
        check_llm_cost_limit_for_provider(
            db_session=db_session,
            tenant_id=get_current_tenant_id(),
            llm_provider_api_key=llm.config.api_key,
            provider=llm.config.model_provider,
            custom_config=llm.config.custom_config,
        )
    return llm


@telemetry_query(mode=QueryMode.SEARCH)
def stream_search_query(
    request: SendSearchQueryRequest,
    user: User,
    primary_llm: LLM | None = None,
    selection_llm_factory: Callable[[], LLM] | None = None,
    audit_actor: AuditActor | None = None,
) -> Generator[
    SearchQueriesPacket | SearchDocsPacket | LLMSelectedDocsPacket | SearchErrorPacket,
    None,
    None,
]:
    """
    Core search function that yields streaming packets.
    Used by both streaming and non-streaming endpoints.

    Reads search settings and access data in one short session, so the LLM
    calls, the embedding and the index search hold no database connection.
    """
    filters = request.filters
    with get_session_with_current_tenant() as db_session:
        require_document_set_access(
            db_session, filters.document_set if filters else None, user
        )
        search_settings = get_current_search_settings(db_session)
        document_index = get_default_document_index(search_settings, None)
        # A keyword-only search embeds nothing. Built in the session: it reads
        # lazy search settings relationships.
        embedding_model = (
            None
            if request.hybrid_alpha == 0.0
            else EmbeddingModel.from_db_model(
                search_settings=search_settings,
                server_host=MODEL_SERVER_HOST,
                server_port=MODEL_SERVER_PORT,
            )
        )
        acl_filters = build_access_filters_for_user(user, db_session)
        forced_document_set = get_forced_document_set_names(db_session)
        federated_retrieval_infos = get_federated_retrieval_functions(
            db_session=db_session,
            user_id=user.id,
            source_types=list(filters.source_type)
            if filters and filters.source_type
            else None,
            document_set_names=filters.document_set if filters else None,
        )

    original_query = request.search_query
    keyword_expansions: list[str] = []

    if request.run_query_expansion:
        try:
            if primary_llm is None:
                primary_llm = get_default_llm()
            keyword_expansions = expand_keywords(
                user_query=original_query,
                llm=primary_llm,
            )
            if keyword_expansions:
                logger.debug(
                    "Query expansion generated %s keyword queries",
                    len(keyword_expansions),
                )
        except Exception as e:
            logger.warning("Query expansion failed: %s; using original query only.", e)
            keyword_expansions = []

    all_executed_queries = [original_query] + keyword_expansions

    if not user.is_anonymous:
        with get_session_with_current_tenant() as db_session:
            create_search_query(
                db_session=db_session,
                user_id=user.id,
                query=request.search_query,
                query_expansions=keyword_expansions or None,
            )

    if not keyword_expansions:
        # Single query (original only) - no threading needed
        chunks = _run_single_search(
            query=original_query,
            filters=request.filters,
            document_index=document_index,
            user=user,
            acl_filters=acl_filters,
            embedding_model=embedding_model,
            federated_retrieval_infos=federated_retrieval_infos,
            forced_document_set=forced_document_set,
            num_hits=request.num_hits,
            hybrid_alpha=request.hybrid_alpha,
        )
    else:
        # Multiple queries - run in parallel and merge with RRF
        # First query is the original (semantic), rest are keyword expansions
        search_functions = [
            (
                _run_single_search,
                (
                    query,
                    request.filters,
                    document_index,
                    user,
                    acl_filters,
                    embedding_model,
                    federated_retrieval_infos,
                    forced_document_set,
                    request.num_hits,
                    request.hybrid_alpha,
                ),
            )
            for query in all_executed_queries
        ]

        all_search_results: list[list[InferenceChunk]] = (
            run_functions_tuples_in_parallel(
                search_functions,
                allow_failures=True,
            )
        )

        # Separate original query results from keyword expansion results
        # Note that in rare cases, the original query may have failed and so we may be
        # just overweighting one set of keyword results, should be not a big deal though.
        original_result = all_search_results[0] if all_search_results else []
        keyword_results = all_search_results[1:] if len(all_search_results) > 1 else []

        valid_results: list[list[InferenceChunk]] = []
        weights: list[float] = []

        if original_result:
            valid_results.append(original_result)
            weights.append(2.0)

        for keyword_result in keyword_results:
            if keyword_result:
                valid_results.append(keyword_result)
                weights.append(1.0)

        if not valid_results:
            logger.warning("All parallel searches returned empty results")
            chunks = []
        else:
            chunks = weighted_reciprocal_rank_fusion(
                ranked_results=valid_results,
                weights=weights,
                id_extractor=lambda chunk: f"{chunk.document_id}_{chunk.chunk_id}",
            )

    sections = merge_individual_chunks(chunks)

    sections = sections[: request.num_hits]
    with get_session_with_current_tenant() as db_session:
        populate_file_ids_on_sections(sections, db_session)

    # Apply LLM document selection if requested
    # num_docs_fed_to_llm_selection specifies how many sections to feed to the LLM for selection
    # The LLM will always try to select TARGET_NUM_SECTIONS_FOR_LLM_SELECTION sections from those fed to it
    # llm_selected_doc_ids will be:
    #   - None if LLM selection was not requested or failed
    #   - Empty list if LLM selection ran but selected nothing
    #   - List of doc IDs if LLM selection succeeded
    run_llm_selection = (
        request.num_docs_fed_to_llm_selection is not None
        and request.num_docs_fed_to_llm_selection >= 1
    )
    llm_selected_doc_ids: list[str] | None = None
    llm_selection_failed = False
    if run_llm_selection and sections:
        try:
            sections_to_evaluate = sections[: request.num_docs_fed_to_llm_selection]
            # A decision-only Search Selection model ranks the sections. Only
            # when there is none, or it fails, is the selection LLM resolved
            # (with its budget check) to select instead.
            selected_sections = _select_with_decision_model(
                sections_to_evaluate, original_query
            )
            if selected_sections is None:
                if primary_llm is None:
                    primary_llm = get_default_llm()
                selection_llm = (
                    selection_llm_factory()
                    if selection_llm_factory is not None
                    else get_search_selection_llm(fallback=primary_llm)
                )
                selected_sections, _ = select_sections_for_expansion(
                    sections=sections_to_evaluate,
                    user_query=original_query,
                    llm=selection_llm,
                    max_sections=TARGET_NUM_SECTIONS_FOR_LLM_SELECTION,
                    try_to_fill_to_max=True,
                    enforce_llm_input_budget=selection_llm is not primary_llm,
                    retry_llm=(
                        partial(_within_cost_limit, primary_llm)
                        if uses_another_model(selection_llm, primary_llm)
                        else None
                    ),
                )
            # Extract unique document IDs from selected sections (may be empty)
            llm_selected_doc_ids = list(
                dict.fromkeys(
                    section.center_chunk.document_id for section in selected_sections
                )
            )
            logger.debug(
                "LLM document selection evaluated %s sections, selected %s sections with doc IDs: %s",
                len(sections_to_evaluate),
                len(selected_sections),
                llm_selected_doc_ids,
            )
        except Exception as e:
            logger.warning("LLM document selection failed: %s", e)
            llm_selection_failed = True
    elif run_llm_selection and not sections:
        llm_selected_doc_ids = []

    search_docs = SearchDocWithContent.from_inference_sections(
        sections,
        include_content=request.include_content,
        is_internet=False,
    )

    emit_audit_event(
        AuditAction.SEARCH_QUERY,
        AuditOutcome.SUCCESS,
        actor=audit_actor or actor_from_user(user),
        extra={
            "api": "search_page",
            "query_expansion_count": len(keyword_expansions),
            **document_id_fields(
                "retrieved_document_ids", (doc.document_id for doc in search_docs)
            ),
            **(
                document_id_fields("selected_document_ids", llm_selected_doc_ids)
                if llm_selected_doc_ids
                else {}
            ),
        },
        query_text=original_query,
    )

    yield SearchQueriesPacket(all_executed_queries=all_executed_queries)

    yield SearchDocsPacket(search_docs=search_docs)

    # Yield LLM selected docs packet if LLM selection was requested
    # - llm_selected_doc_ids is None if selection failed
    # - llm_selected_doc_ids is empty list if no docs were selected
    # - llm_selected_doc_ids is list of IDs if docs were selected
    if run_llm_selection:
        yield LLMSelectedDocsPacket(
            llm_selected_doc_ids=None if llm_selection_failed else llm_selected_doc_ids
        )


def gather_search_stream(
    packets: Generator[
        SearchQueriesPacket
        | SearchDocsPacket
        | LLMSelectedDocsPacket
        | SearchErrorPacket,
        None,
        None,
    ],
) -> SearchFullResponse:
    """
    Aggregate all streaming packets into SearchFullResponse.
    """
    all_executed_queries: list[str] = []
    search_docs: list[SearchDocWithContent] = []
    llm_selected_doc_ids: list[str] | None = None
    error: str | None = None

    for packet in packets:
        if isinstance(packet, SearchQueriesPacket):
            all_executed_queries = packet.all_executed_queries
        elif isinstance(packet, SearchDocsPacket):
            search_docs = packet.search_docs
        elif isinstance(packet, LLMSelectedDocsPacket):
            llm_selected_doc_ids = packet.llm_selected_doc_ids
        elif isinstance(packet, SearchErrorPacket):
            error = packet.error

    return SearchFullResponse(
        all_executed_queries=all_executed_queries,
        search_docs=search_docs,
        doc_selection_reasoning=None,
        llm_selected_doc_ids=llm_selected_doc_ids,
        error=error,
    )
