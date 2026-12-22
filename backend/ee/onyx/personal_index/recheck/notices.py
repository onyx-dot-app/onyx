"""Check notices: what a search tells the model about the chunks that the
re-check left out.

A notice names the connector, the reason and how many documents. It never
holds a title, link or text: the source did not confirm that the user may read
those documents, and a title alone can tell a user what a document they lost
access to is about. The count is safe only for documents in the user's own
index (USER_PAIR) or granted to the user in Postgres (SYNC_CHECK).

A CONTENT_WINDOW document (stack B) is a candidate because the template's
content pair holds it, not because the user had access. A count of such
documents tells the user how many documents that match the query exist, also
the ones they cannot read. Whether any window document matched is a leak
too. So a window target gives no notice at all. The search instead gets
notices from the user's window state, on every search and with no count
(run.py, window_notices): FIRST_LISTING per window connector, and
CREDENTIAL_ERROR when the user's connection needs a reconnect."""

from collections import defaultdict
from collections.abc import Iterable, Mapping

from pydantic import BaseModel, ConfigDict

from ee.onyx.personal_index.check_target import CheckTarget
from onyx.configs.constants import DocumentSource
from onyx.context.search.models import RecheckNotice, RecheckNoticeReason


class NoticeConnector(BaseModel):
    """What a notice says about a target's connector."""

    model_config = ConfigDict(frozen=True)

    name: str
    source: DocumentSource


class DroppedDocument(BaseModel):
    model_config = ConfigDict(frozen=True)

    target: CheckTarget
    reason: RecheckNoticeReason
    document_id: str


def build_recheck_notices(
    dropped: Iterable[DroppedDocument],
    connectors: Mapping[int, NoticeConnector],
) -> list[RecheckNotice]:
    """One notice per (connector, reason), with the number of distinct
    documents. In the order each (connector, reason) is first seen."""
    documents: dict[tuple[int, int, RecheckNoticeReason], set[str]] = defaultdict(set)
    for item in dropped:
        documents[
            (item.target.connector_id, item.target.integration_id, item.reason)
        ].add(item.document_id)
    return [
        RecheckNotice(
            source=connectors[connector_id].source,
            connector_id=connector_id,
            connector_name=connectors[connector_id].name,
            integration_id=integration_id,
            reason=reason,
            document_count=len(document_ids),
        )
        for (connector_id, integration_id, reason), document_ids in documents.items()
    ]
