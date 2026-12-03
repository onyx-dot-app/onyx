from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from onyx.access.access import censor_chunks_for_user
from onyx.auth.permissions import require_permission
from onyx.configs.constants import PUBLIC_API_TAGS
from onyx.context.search.models import IndexFilters, InferenceChunk
from onyx.context.search.preprocessing.access_filters import (
    build_access_filters_for_user,
)
from onyx.db.engine.sql_engine import get_session
from onyx.db.enums import Permission
from onyx.db.models import SearchSettings, User
from onyx.db.search_settings import get_current_search_settings
from onyx.document_index.factory import get_default_document_index
from onyx.document_index.interfaces import DocumentSectionRequest
from onyx.document_index.opensearch.constants import (
    DEFAULT_OPENSEARCH_MAX_RESULT_WINDOW,
)
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.natural_language_processing.utils import get_tokenizer
from onyx.prompts.prompt_utils import build_doc_context_str
from onyx.server.api_key_usage import check_api_key_usage
from onyx.server.documents.models import (
    DOCUMENT_CONTENT_DEFAULT_MAX_CHARS,
    DOCUMENT_CONTENT_MAX_CHARS,
    ChunkInfo,
    DocumentContent,
    DocumentInfo,
)
from onyx.server.utils_vector_db import require_vector_db
from onyx.utils.audit import (
    AuditAction,
    AuditOutcome,
    actor_from_user,
    emit_audit_event,
)

router = APIRouter(prefix="/document")


# Chunk indexes per content read query. A default read of 100,000 characters
# usually needs one or two queries.
_CONTENT_CHUNKS_PER_QUERY = 32


def _user_index_filters(user: User, db_session: Session) -> IndexFilters:
    """The access filters of search, for reads by document id."""
    user_access_filters = build_access_filters_for_user(user, db_session)
    return IndexFilters(
        access_control_list=user_access_filters.access_control_list,
        cc_pair_access=user_access_filters.cc_pair_access,
    )


def _retrieve_chunks_for_user(
    request: DocumentSectionRequest,
    user: User,
    db_session: Session,
    search_settings: SearchSettings,
    batch_retrieval: bool = False,
) -> list[InferenceChunk]:
    """Chunks of one document, with the same access filters as search."""
    document_index = get_default_document_index(search_settings, None)
    return censor_chunks_for_user(
        document_index.id_based_retrieval(
            chunk_requests=[request],
            filters=_user_index_filters(user, db_session),
            batch_retrieval=batch_retrieval,
        ),
        user,
    )


# Have to use a query parameter as FastAPI is interpreting the URL type document_ids
# as a different path
@router.get("/document-size-info", dependencies=[Depends(require_vector_db)])
def get_document_info(
    document_id: str = Query(...),
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> DocumentInfo:
    search_settings = get_current_search_settings(db_session)
    inference_chunks = _retrieve_chunks_for_user(
        DocumentSectionRequest(document_id=document_id),
        user,
        db_session,
        search_settings,
    )

    if not inference_chunks:
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "Document not found")

    contents = [chunk.content for chunk in inference_chunks]

    combined_contents = "\n".join(contents)

    # get actual document context used for LLM
    first_chunk = inference_chunks[0]
    tokenizer_encode = get_tokenizer(
        provider_type=search_settings.provider_type,
        model_name=search_settings.model_name,
    ).encode
    full_context_str = build_doc_context_str(
        semantic_identifier=first_chunk.semantic_identifier,
        source_type=first_chunk.source_type,
        content=combined_contents,
        metadata_dict=first_chunk.metadata,
        updated_at=first_chunk.updated_at,
        ind=0,
    )

    return DocumentInfo(
        num_chunks=len(inference_chunks),
        num_tokens=len(tokenizer_encode(full_context_str)),
    )


@router.get(
    "/content",
    dependencies=[Depends(require_vector_db), Depends(check_api_key_usage)],
    tags=PUBLIC_API_TAGS,
)
def get_document_content(
    document_id: str = Query(...),
    max_chars: int = Query(
        DOCUMENT_CONTENT_DEFAULT_MAX_CHARS, ge=1, le=DOCUMENT_CONTENT_MAX_CHARS
    ),
    user: User = Depends(require_permission(Permission.READ_SEARCH)),
    db_session: Session = Depends(get_session),
) -> DocumentContent:
    """
    Get the indexed text of one document, cut to `max_chars` characters.

    Applies the same document permissions as search: a document the caller
    cannot search, or one an admin hid, returns 404.
    """
    document_index = get_default_document_index(
        get_current_search_settings(db_session), None
    )
    filters = _user_index_filters(user, db_session)
    # Read chunk indexes in order, a range at a time, and stop once the text is
    # longer than max_chars. The text is then always a contiguous prefix.
    chunks: list[InferenceChunk] = []
    text_length = -1  # The joined length: one "\n" between chunks.
    truncated = True
    for start in range(
        0, DEFAULT_OPENSEARCH_MAX_RESULT_WINDOW, _CONTENT_CHUNKS_PER_QUERY
    ):
        end = start + _CONTENT_CHUNKS_PER_QUERY - 1
        retrieved = document_index.id_based_retrieval(
            chunk_requests=[
                DocumentSectionRequest(
                    document_id=document_id, min_chunk_ind=start, max_chunk_ind=end
                )
            ],
            filters=filters,
        )
        batch = sorted(
            censor_chunks_for_user(retrieved, user), key=lambda chunk: chunk.chunk_id
        )
        chunks.extend(batch)
        text_length += sum(len(chunk.content) + 1 for chunk in batch)
        if text_length > max_chars:
            break
        # Censoring can drop chunks, so the uncensored count finds the end.
        if len(retrieved) < _CONTENT_CHUNKS_PER_QUERY:
            truncated = False
            break
    if not chunks:
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "Document not found")

    first = chunks[0]
    content = "\n".join(chunk.content for chunk in chunks)
    emit_audit_event(
        AuditAction.FILE_DOWNLOAD,
        AuditOutcome.SUCCESS,
        actor=actor_from_user(user),
        resource_type="document",
        resource_id=document_id,
    )
    return DocumentContent(
        document_id=document_id,
        title=first.semantic_identifier,
        link=first.source_links[0] if first.source_links else None,
        source_type=first.source_type.value,
        updated_at=first.updated_at,
        metadata=first.metadata,
        content=content[:max_chars],
        truncated=truncated,
    )


@router.get("/chunk-info", dependencies=[Depends(require_vector_db)])
def get_chunk_info(
    document_id: str = Query(...),
    chunk_id: int = Query(...),
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> ChunkInfo:
    search_settings = get_current_search_settings(db_session)
    inference_chunks = _retrieve_chunks_for_user(
        DocumentSectionRequest(
            document_id=document_id,
            min_chunk_ind=chunk_id,
            max_chunk_ind=chunk_id,
        ),
        user,
        db_session,
        search_settings,
        batch_retrieval=True,
    )

    if not inference_chunks:
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "Chunk not found")

    chunk_content = inference_chunks[0].content

    tokenizer_encode = get_tokenizer(
        provider_type=search_settings.provider_type,
        model_name=search_settings.model_name,
    ).encode

    return ChunkInfo(
        content=chunk_content, num_tokens=len(tokenizer_encode(chunk_content))
    )
