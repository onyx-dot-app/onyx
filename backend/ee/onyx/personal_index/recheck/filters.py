"""Personal index changes to the index query."""

from sqlalchemy.orm import Session

from ee.onyx.db.personal_index_recheck import (
    get_personal_only_document_ids,
    get_window_content_pair_ids,
)
from ee.onyx.personal_index.exclusion import get_excluded_documents
from ee.onyx.personal_index.recheck.run import run_personal_index_recheck
from onyx.access.personal_index_gate import personal_index_recheck_needed
from onyx.context.search.models import InferenceChunk
from onyx.db.models import User
from shared_configs.contextvars import get_current_tenant_id


def get_excluded_document_ids_for_search(user: User) -> list[str] | None:
    """The user's exclusion set: documents the source answered REVOKED for
    in the last EXCLUSION_TTL_S. The index query leaves them out (must_not),
    so the next search fills its results with other documents and does not
    wait for the revoke task. None when the set is empty or the user is
    anonymous (no user pair, so no set). Not gated on the personal-index flag,
    as the re-check is not."""
    if user.is_anonymous:
        return None
    return get_excluded_documents(get_current_tenant_id(), user.id) or None


def get_recheck_candidate_cc_pair_ids(user: User, db_session: Session) -> list[int]:
    """Stack B: the content pairs whose documents are candidates for the
    user before the first listing of their user pair. The index query ORs
    them into the access clause, and the re-check (CONTENT_WINDOW) asks the
    source about each such document. Empty for the anonymous user, who has
    no user pair (contracts 6.8)."""
    if user.is_anonymous or not personal_index_recheck_needed(db_session):
        return []
    return sorted(get_window_content_pair_ids(db_session, user.id).values())


def recheck_admin_search_chunks(
    db_session: Session, chunks: list[InferenceChunk], user: User
) -> list[InferenceChunk]:
    """Admin search shows no user's personal documents, whatever the admin's
    own access: it first leaves out each document that only user pairs hold
    (``get_personal_only_document_ids``), with no source call. A document
    that a STANDARD or CONTENT pair also grants stays, and the re-check runs
    on what is left, as for any reader, so a grant that needs a check at
    the source (a synced grant of a connector with a search-time check) is
    still checked for the admin."""
    if not personal_index_recheck_needed(db_session):
        return chunks
    personal = get_personal_only_document_ids(
        db_session, {chunk.document_id for chunk in chunks}
    )
    return run_personal_index_recheck(
        [chunk for chunk in chunks if chunk.document_id not in personal], user, None
    )
