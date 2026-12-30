"""Listing-only user pairs (personal index, stack B).

A user pair on a template with a content pair never downloads. Its attempt
runs only the source's slim listing with the user's token, and adds the
pair's row for each listed document that the content pair indexed. The
content pair fetches the content one time for every user."""

from uuid import uuid4

from celery import Celery
from sqlalchemy.orm import Session

from onyx.background.celery.tasks.pruning.hierarchy_claims import (
    prune_hierarchy_claims,
)
from onyx.configs.app_configs import DOCUMENT_CLEANUP_BATCH_SIZE
from onyx.configs.constants import DocumentSource
from onyx.connectors.exceptions import CredentialInvalidError
from onyx.connectors.interfaces import BaseConnector, PermissionRecheckConnector
from onyx.connectors.models import HierarchyNode, SlimDocumentStub
from onyx.connectors.personal_index.build import (
    class_can_list_only,
    recheck_connector_class,
)
from onyx.db.connector import mark_ccpair_as_pruned
from onyx.db.document import get_document_ids_for_connector_credential_pair
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import CCPairRole
from onyx.db.hierarchy import (
    get_hierarchy_node_ids_with_ancestors,
    source_has_document_hierarchy_nodes,
)
from onyx.db.models import Connector, ConnectorCredentialPair
from onyx.db.personal_index import get_content_pair
from onyx.redis.redis_connector_prune import send_document_cleanup_task
from onyx.redis.redis_pool import get_redis_client
from onyx.utils.logger import setup_logger

logger = setup_logger()

# Seconds between the listings of a user pair when the template sets no
# relist_freq.
DEFAULT_RELIST_FREQ_S = 24 * 3600


def listing_only_content_pair(
    db_session: Session, cc_pair: ConnectorCredentialPair
) -> ConnectorCredentialPair | None:
    """The template's live content pair when ``cc_pair`` is a user pair that
    lists only; else None."""
    if cc_pair.role != CCPairRole.USER:
        return None
    return get_content_pair(db_session, cc_pair.connector_id)


def relist_freq_s(connector: Connector) -> int:
    return connector.relist_freq or DEFAULT_RELIST_FREQ_S


def second_listing_after_s(connector: Connector) -> int | None:
    """The source class's ``second_listing_after_s``, or None."""
    connector_class = recheck_connector_class(connector.source)
    return None if connector_class is None else connector_class.second_listing_after_s


def connector_can_list_only(connector: BaseConnector) -> bool:
    """The connector can run a listing-only attempt (``class_can_list_only``)."""
    return class_can_list_only(type(connector))


def ensure_listing_workspace(connector: BaseConnector, template: Connector) -> None:
    """Raises CredentialInvalidError when the user's sign-in reads another
    workspace than the template's content credential: the listing would
    match nothing that the content pair indexed. The attempt fails with the
    message, and repeated failures show Reconnect."""
    if template.content_workspace is None or not isinstance(
        connector, PermissionRecheckConnector
    ):
        return
    workspace = connector.personal_index_workspace()
    if workspace is not None and workspace != template.content_workspace:
        raise CredentialInvalidError(
            "This sign-in reads another workspace than the one the template "
            "indexes. Sign in again and choose the template's workspace."
        )


class ListingRecord:
    """What a listing-only run listed. A run that lists the whole window from
    the start, with no failure, removes the pair's rows that it did not list
    (``remove_unlisted_rows``): the pair has no scheduled prune."""

    def __init__(self, rows_before: set[str]) -> None:
        # The pair's documents before the listing. A row added later is left
        # for the next listing, as a prune leaves it.
        self.rows_before = rows_before
        self.parents: dict[str, str | None] = {}
        self.node_raw_ids: set[str] = set()

    @classmethod
    def start(cls, connector_id: int, credential_id: int) -> "ListingRecord":
        with get_session_with_current_tenant() as db_session:
            return cls(
                set(
                    get_document_ids_for_connector_credential_pair(
                        db_session, connector_id, credential_id
                    )
                )
            )

    def add_stubs(self, stubs: list[SlimDocumentStub]) -> None:
        for stub in stubs:
            self.parents[stub.id] = stub.parent_hierarchy_raw_node_id

    def add_nodes(self, nodes: list[HierarchyNode]) -> None:
        self.node_raw_ids.update(node.raw_node_id for node in nodes)


def remove_unlisted_rows(
    celery_app: Celery,
    tenant_id: str,
    record: ListingRecord,
    *,
    cc_pair_id: int,
    connector_id: int,
    credential_id: int,
    source: DocumentSource,
) -> int:
    """After a complete listing: queues the removal of the pair's rows for
    the documents it did not list (a document no other pair links is
    deleted), removes its claims on nodes above no listed document, and
    records the prune. Returns the documents queued."""
    unlisted = sorted(record.rows_before - record.parents.keys())
    for start in range(0, len(unlisted), DOCUMENT_CLEANUP_BATCH_SIZE):
        send_document_cleanup_task(
            celery_app,
            task_id=f"listing_only_cleanup_{cc_pair_id}_{uuid4()}",
            document_ids=unlisted[start : start + DOCUMENT_CLEANUP_BATCH_SIZE],
            connector_id=connector_id,
            credential_id=credential_id,
            tenant_id=tenant_id,
            prune_cc_pair_id=None,
        )
    with get_session_with_current_tenant() as db_session:
        live_node_ids = get_hierarchy_node_ids_with_ancestors(
            db_session=db_session,
            source=source,
            raw_node_ids={
                parent for parent in record.parents.values() if parent is not None
            }
            | record.node_raw_ids,
            node_ids=set(),
            document_ids=(
                set(record.parents)
                if source_has_document_hierarchy_nodes(db_session, source)
                else set()
            ),
        )
        prune_hierarchy_claims(
            db_session,
            get_redis_client(),
            source=source,
            cc_pair_id=cc_pair_id,
            connector_id=connector_id,
            credential_id=credential_id,
            live_node_ids=live_node_ids,
        )
        mark_ccpair_as_pruned(cc_pair_id, db_session, served_prune_request_at=None)
    logger.info(
        "Listing-only pair pruned: cc_pair=%s unlisted_rows=%s",
        cc_pair_id,
        len(unlisted),
    )
    return len(unlisted)
