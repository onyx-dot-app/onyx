"""Gate for query-time cc-pair access filtering."""

from sqlalchemy.orm import Session

from onyx.context.search.models import CCPairAccessMode
from onyx.document_index.opensearch.cc_pair_ids_backfill import (
    is_cc_pair_ids_backfill_complete,
)


def get_cc_pair_access_mode(db_session: Session) -> CCPairAccessMode:
    """ENFORCE when every cc-pair of this tenant's index has cc_pair_ids on its
    chunks; otherwise BACKFILL_PENDING."""
    if is_cc_pair_ids_backfill_complete(db_session):
        return CCPairAccessMode.ENFORCE
    return CCPairAccessMode.BACKFILL_PENDING
