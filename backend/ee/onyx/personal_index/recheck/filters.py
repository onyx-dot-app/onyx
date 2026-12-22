"""Personal index changes to the index query."""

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
