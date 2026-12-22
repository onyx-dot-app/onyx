from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from onyx.access.access import censor_chunks_for_user
from onyx.access.hierarchy_access import get_user_external_group_ids
from onyx.auth.permissions import require_permission
from onyx.configs.chat_configs import NUM_RETURNED_HITS
from onyx.configs.constants import DocumentSource
from onyx.context.search.models import IndexFilters, SearchDoc
from onyx.context.search.preprocessing.access_filters import (
    build_access_filters_for_user,
)
from onyx.db.engine.sql_engine import get_session
from onyx.db.enums import Permission
from onyx.db.models import User
from onyx.db.search_settings import get_current_search_settings
from onyx.db.tag import find_tags
from onyx.document_index.factory import get_default_document_index
from onyx.server.query_and_chat.models import (
    AdminSearchRequest,
    AdminSearchResponse,
    SourceTag,
    TagResponse,
)
from onyx.server.utils_vector_db import require_vector_db
from onyx.utils.logger import setup_logger
from onyx.utils.variable_functionality import fetch_ee_implementation_or_noop
from shared_configs.contextvars import get_current_tenant_id

logger = setup_logger()

admin_router = APIRouter(prefix="/admin")
basic_router = APIRouter(prefix="/query")

MAX_VALID_TAGS_LIMIT = 100


@admin_router.post("/search", dependencies=[Depends(require_vector_db)])
def admin_search(
    question: AdminSearchRequest,
    user: User = Depends(require_permission(Permission.FULL_ADMIN_PANEL_ACCESS)),
    db_session: Session = Depends(get_session),
) -> AdminSearchResponse:
    tenant_id = get_current_tenant_id()

    query = question.query
    logger.notice("Received admin search query: %s", query)
    user_access_filters = build_access_filters_for_user(user, db_session)

    final_filters = IndexFilters(
        source_type=question.filters.source_type,
        document_set=question.filters.document_set,
        created_at_range=question.filters.created_at_range,
        updated_at_range=question.filters.updated_at_range,
        tags=question.filters.tags,
        access_control_list=user_access_filters.access_control_list,
        cc_pair_access=user_access_filters.cc_pair_access,
        tenant_id=tenant_id,
        excluded_document_ids=fetch_ee_implementation_or_noop(
            "onyx.personal_index.recheck.filters",
            "get_excluded_document_ids_for_search",
            None,
        )(user),
    )
    search_settings = get_current_search_settings(db_session)
    document_index = get_default_document_index(search_settings, None)

    if not query or query.strip() == "":
        matching_chunks = document_index.random_retrieval(filters=final_filters)
    else:
        matching_chunks = document_index.keyword_retrieval(
            query=query,
            filters=final_filters,
            num_to_retrieve=NUM_RETURNED_HITS,
            # Admin search should expose hidden documents so admins can inspect
            # / unhide them.
            include_hidden=True,
        )

    # The index ACL alone lets personal index chunks through: the re-check
    # runs on every path that hands chunk content to a user.
    matching_chunks = censor_chunks_for_user(matching_chunks, user)
    documents = SearchDoc.from_chunks_or_sections(matching_chunks)

    deduplicated_documents: list[SearchDoc] = []
    seen_documents: set[str] = set()
    for document in documents:
        if document.document_id not in seen_documents:
            deduplicated_documents.append(document)
            seen_documents.add(document.document_id)
    return AdminSearchResponse(documents=deduplicated_documents)


@basic_router.get("/valid-tags")
def get_tags(
    match_pattern: str | None = None,
    # If this is empty or None, then tags for all sources are considered
    sources: list[DocumentSource] | None = None,
    allow_prefix: bool = True,  # This is currently the only option
    limit: int = 50,
    user: User = Depends(require_permission(Permission.READ_SEARCH)),
    db_session: Session = Depends(get_session),
) -> TagResponse:
    if not allow_prefix:
        raise NotImplementedError("Cannot disable prefix match for now")

    limit = min(max(limit, 1), MAX_VALID_TAGS_LIMIT)

    key_prefix = match_pattern
    value_prefix = match_pattern
    require_both_to_match = False

    EQUAL_PAT = "="
    if match_pattern and EQUAL_PAT in match_pattern:
        split_pattern = match_pattern.split(EQUAL_PAT)
        key_prefix = split_pattern[0]
        value_prefix = EQUAL_PAT.join(split_pattern[1:])
        require_both_to_match = True

    db_tags = find_tags(
        tag_key_prefix=key_prefix,
        tag_value_prefix=value_prefix,
        sources=sources,
        limit=limit,
        db_session=db_session,
        user_email=user.email,
        prior_emails=user.prior_emails,
        external_group_ids=get_user_external_group_ids(db_session, user),
        user_id=user.id,
        require_both_to_match=require_both_to_match,
    )
    server_tags = [
        SourceTag(
            tag_key=db_tag.tag_key, tag_value=db_tag.tag_value, source=db_tag.source
        )
        for db_tag in db_tags
    ]
    return TagResponse(tags=server_tags)
