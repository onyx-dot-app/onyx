from collections import defaultdict
from datetime import datetime

from sqlalchemy.orm import Session

from onyx.access.access import censor_chunks_for_user
from onyx.connectors.personal_index.models import RecheckAnswers
from onyx.context.search.models import (
    BaseFilters,
    ChunkIndexRequest,
    ChunkSearchRequest,
    IndexFilters,
    InferenceChunk,
    InferenceSection,
    PersonaSearchInfo,
    RecheckNotice,
    TimeRange,
    UserAccessFilters,
)
from onyx.context.search.preprocessing.access_filters import (
    build_access_filters_for_user,
)
from onyx.context.search.retrieval.search_runner import search_chunks
from onyx.context.search.utils import inference_section_from_chunks
from onyx.db.document_set import require_document_set_access
from onyx.db.models import User
from onyx.document_index.interfaces import DocumentIndex
from onyx.federated_connectors.federated_retrieval import FederatedRetrievalInfo
from onyx.natural_language_processing.english_stopwords import strip_stopwords
from onyx.natural_language_processing.search_nlp_models import EmbeddingModel
from onyx.utils.logger import setup_logger
from onyx.utils.timing import log_function_time
from onyx.utils.variable_functionality import fetch_ee_implementation_or_noop
from shared_configs.configs import MULTI_TENANT
from shared_configs.contextvars import get_current_tenant_id

logger = setup_logger()


def apply_search_start_floor(
    updated_at_range: TimeRange | None, search_start_date: datetime | None
) -> TimeRange | None:
    """The persona's search_start_date is a floor on the updated-at range that a
    request can raise but never loosen."""
    floor_starts = [
        bound
        for bound in (
            updated_at_range.start if updated_at_range else None,
            search_start_date,
        )
        if bound is not None
    ]
    if not floor_starts:
        return updated_at_range
    return TimeRange(
        start=max(floor_starts),
        end=updated_at_range.end if updated_at_range else None,
    )


@log_function_time()
def _build_index_filters(
    user_provided_filters: BaseFilters | None,
    user: User,  # Used for ACLs, anonymous users only see public docs
    project_id_filter: int | None,
    persona_id_filter: int | None,
    persona_document_sets: list[str] | None,
    persona_time_cutoff: datetime | None,
    db_session: Session | None = None,
    attached_document_ids: list[str] | None = None,
    hierarchy_node_ids: list[int] | None = None,
    acl_filters: UserAccessFilters | None = None,
    # Search UI only: the operator-forced document-set scope
    # (get_forced_document_set_names), applied as a hard AND restriction.
    forced_document_set: list[str] | None = None,
) -> IndexFilters:
    base_filters = user_provided_filters or BaseFilters()

    # When the caller supplies document set names, enforce that the user has view
    # access to each one. This closes the API-layer bypass where a user could
    # override the persona's configured document sets with arbitrary names.
    # Skipped when no db_session is available for the lookup.
    if db_session is not None:
        require_document_set_access(db_session, base_filters.document_set, user)

    # The request's document sets only narrow an agent that has its own
    # knowledge. The index ORs the knowledge elements, so the request's sets
    # cannot join them: they go into the AND clause.
    requested_document_sets = base_filters.document_set or None
    agent_has_knowledge = bool(
        persona_document_sets
        or attached_document_ids
        or hierarchy_node_ids
        or persona_id_filter is not None
    )
    document_set_filter = persona_document_sets
    if requested_document_sets is not None and not agent_has_knowledge:
        document_set_filter = requested_document_sets
    elif requested_document_sets is not None:
        if forced_document_set is not None:
            raise RuntimeError(
                "Bug: only the Search UI forces document sets, and it has no agent"
            )
        forced_document_set = requested_document_sets

    updated_at_range = apply_search_start_floor(
        base_filters.updated_at_range, persona_time_cutoff
    )

    source_filter = base_filters.source_type

    if acl_filters is not None:
        user_access_filters = acl_filters
    else:
        if db_session is None:
            raise ValueError("Either db_session or acl_filters must be provided")
        user_access_filters = build_access_filters_for_user(user, db_session)

    final_filters = IndexFilters(
        project_id_filter=project_id_filter,
        persona_id_filter=persona_id_filter,
        source_type=source_filter,
        document_set=document_set_filter,
        created_at_range=base_filters.created_at_range,
        updated_at_range=updated_at_range,
        tags=base_filters.tags,
        access_control_list=user_access_filters.access_control_list,
        cc_pair_access=user_access_filters.cc_pair_access,
        recheck_candidate_cc_pair_ids=user_access_filters.recheck_candidate_cc_pair_ids
        or None,
        tenant_id=get_current_tenant_id() if MULTI_TENANT else None,
        attached_document_ids=attached_document_ids,
        hierarchy_node_ids=hierarchy_node_ids,
        forced_document_set=forced_document_set,
        excluded_document_ids=fetch_ee_implementation_or_noop(
            "onyx.personal_index.recheck.filters",
            "get_excluded_document_ids_for_search",
            None,
        )(user),
    )

    return final_filters


def merge_individual_chunks(
    chunks: list[InferenceChunk],
) -> list[InferenceSection]:
    """Merge adjacent chunks from the same document into sections.

    Chunks are considered adjacent if their chunk_ids differ by 1 and they
    are from the same document. The section maintains the position of the
    first chunk in the original list.
    """
    if not chunks:
        return []

    # Create a mapping from (document_id, chunk_id) to original index
    # This helps us find the chunk that appears first in the original list
    chunk_to_original_index: dict[tuple[str, int], int] = {}
    for idx, chunk in enumerate(chunks):
        chunk_to_original_index[(chunk.document_id, chunk.chunk_id)] = idx

    doc_chunks: dict[str, list[InferenceChunk]] = defaultdict(list)
    for chunk in chunks:
        doc_chunks[chunk.document_id].append(chunk)

    for doc_id in doc_chunks:
        doc_chunks[doc_id].sort(key=lambda c: c.chunk_id)

    # Create a mapping from (document_id, chunk_id) to the section it belongs to
    # This helps us maintain the original order
    chunk_to_section: dict[tuple[str, int], InferenceSection] = {}

    for doc_chunk_list in doc_chunks.values():
        if not doc_chunk_list:
            continue

        current_section_chunks = [doc_chunk_list[0]]

        for i in range(1, len(doc_chunk_list)):
            prev_chunk = doc_chunk_list[i - 1]
            curr_chunk = doc_chunk_list[i]

            if curr_chunk.chunk_id == prev_chunk.chunk_id + 1:
                current_section_chunks.append(curr_chunk)
            else:
                # Create section from previous chunks
                # Find the chunk that appears first in the original list
                center_chunk = min(
                    current_section_chunks,
                    key=lambda c: chunk_to_original_index.get(
                        (c.document_id, c.chunk_id), float("inf")
                    ),
                )
                section = inference_section_from_chunks(
                    center_chunk=center_chunk,
                    chunks=current_section_chunks.copy(),
                )
                if section:
                    for chunk in current_section_chunks:
                        chunk_to_section[(chunk.document_id, chunk.chunk_id)] = section

                current_section_chunks = [curr_chunk]

        if current_section_chunks:
            # Find the chunk that appears first in the original list
            center_chunk = min(
                current_section_chunks,
                key=lambda c: chunk_to_original_index.get(
                    (c.document_id, c.chunk_id), float("inf")
                ),
            )
            section = inference_section_from_chunks(
                center_chunk=center_chunk,
                chunks=current_section_chunks.copy(),
            )
            if section:
                for chunk in current_section_chunks:
                    chunk_to_section[(chunk.document_id, chunk.chunk_id)] = section

    # Build result list maintaining original order
    # Use (document_id, chunk_id) of center_chunk as unique identifier for sections
    seen_section_ids: set[tuple[str, int]] = set()
    result: list[InferenceSection] = []

    for chunk in chunks:
        section = chunk_to_section.get((chunk.document_id, chunk.chunk_id))
        if section:
            section_id = (
                section.center_chunk.document_id,
                section.center_chunk.chunk_id,
            )
            if section_id not in seen_section_ids:
                seen_section_ids.add(section_id)
                result.append(section)
        else:
            single_section = inference_section_from_chunks(
                center_chunk=chunk,
                chunks=[chunk],
            )
            if single_section:
                single_section_id = (
                    single_section.center_chunk.document_id,
                    single_section.center_chunk.chunk_id,
                )
                if single_section_id not in seen_section_ids:
                    seen_section_ids.add(single_section_id)
                    result.append(single_section)

    return result


@log_function_time(debug_only=True)
def search_pipeline(
    chunk_search_request: ChunkSearchRequest,
    document_index: DocumentIndex,
    # Used for ACLs and federated search, anonymous users only see public docs
    user: User,
    persona_search_info: PersonaSearchInfo | None,
    db_session: Session | None = None,
    # Document index metadata filters for overflowing user files.  NOT the raw IDs
    # of the current project/persona — only set when user files couldn't fit
    # in the LLM context and need to be searched via vector DB.
    project_id_filter: int | None = None,
    persona_id_filter: int | None = None,
    acl_filters: UserAccessFilters | None = None,
    embedding_model: EmbeddingModel | None = None,
    prefetched_federated_retrieval_infos: list[FederatedRetrievalInfo] | None = None,
    # Search UI only: the operator-forced document-set scope
    # (get_forced_document_set_names). Chat and other callers leave this None.
    forced_document_set: list[str] | None = None,
    # Personal index: collects a notice per connector whose chunks the
    # re-check left out.
    recheck_notices: list[RecheckNotice] | None = None,
    # Personal index: the re-check answers that the parallel queries of the
    # request share.
    recheck_answers: RecheckAnswers | None = None,
) -> list[InferenceChunk]:
    persona_document_sets: list[str] | None = (
        persona_search_info.document_set_names if persona_search_info else None
    )
    persona_time_cutoff: datetime | None = (
        persona_search_info.search_start_date if persona_search_info else None
    )
    attached_document_ids: list[str] | None = (
        persona_search_info.attached_document_ids or None
        if persona_search_info
        else None
    )
    hierarchy_node_ids: list[int] | None = (
        persona_search_info.hierarchy_node_ids or None if persona_search_info else None
    )

    filters = _build_index_filters(
        user_provided_filters=chunk_search_request.user_selected_filters,
        user=user,
        project_id_filter=project_id_filter,
        persona_id_filter=persona_id_filter,
        persona_document_sets=persona_document_sets,
        persona_time_cutoff=persona_time_cutoff,
        db_session=db_session,
        attached_document_ids=attached_document_ids,
        hierarchy_node_ids=hierarchy_node_ids,
        acl_filters=acl_filters,
        forced_document_set=forced_document_set,
    )

    query_keywords = strip_stopwords(chunk_search_request.query)

    query_request = ChunkIndexRequest(
        query=chunk_search_request.query,
        hybrid_alpha=chunk_search_request.hybrid_alpha,
        recency_bias_multiplier=chunk_search_request.recency_bias_multiplier,
        query_keywords=query_keywords,
        filters=filters,
        limit=chunk_search_request.limit,
    )

    retrieved_chunks = search_chunks(
        query_request=query_request,
        user_id=user.id if user else None,
        document_index=document_index,
        db_session=db_session,
        embedding_model=embedding_model,
        prefetched_federated_retrieval_infos=prefetched_federated_retrieval_infos,
    )

    return censor_chunks_for_user(
        retrieved_chunks, user, recheck_notices, recheck_answers
    )
