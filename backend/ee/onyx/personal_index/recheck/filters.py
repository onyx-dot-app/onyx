"""Personal index changes to the index query."""

from sqlalchemy.orm import Session

from ee.onyx.db.personal_index_recheck import get_window_content_pair_ids
from ee.onyx.personal_index.exclusion import get_excluded_documents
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
    if user.is_anonymous:
        return []
    return sorted(get_window_content_pair_ids(db_session, user.id).values())
