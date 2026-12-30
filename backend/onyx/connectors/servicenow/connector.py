"""ServiceNow Knowledge: published articles of the knowledge bases the
credential can read, with knowledge bases and categories as folders.

Access is the connector's access type (public or groups). ServiceNow user
criteria are not synced, so a group connector needs an admin to pick the
Onyx groups that match the knowledge bases.
"""

import time
from collections.abc import Callable, Iterator, Sequence
from datetime import date, datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any, ClassVar

from typing_extensions import override

from onyx.configs.constants import DocumentSource
from onyx.connectors.credentials_provider import OnyxStaticCredentialsProvider
from onyx.connectors.exceptions import ConnectorValidationError
from onyx.connectors.interfaces import (
    CheckpointedConnector,
    CheckpointedSlimConnector,
    CheckpointOutput,
    CredentialsConnector,
    CredentialsProviderInterface,
    GenerateSlimDocumentOutput,
    PermissionRecheckConnector,
    SecondsSinceUnixEpoch,
    SlimCheckpointOutput,
    SlimConnector,
)
from onyx.connectors.models import (
    ConnectorCheckpoint,
    ConnectorMissingCredentialError,
    Document,
    HierarchyNode,
    ImageSection,
    SlimDocument,
    SlimDocumentStub,
    TabularSection,
    TextSection,
)
from onyx.connectors.personal_index.models import AccessResult, DocumentAccessCheck
from onyx.connectors.servicenow.config import SYS_ID_PATTERN
from onyx.connectors.servicenow.models import (
    PUBLISHED_STATE,
    ServiceNowArticle,
    ServiceNowCategory,
    ServiceNowKnowledgeBase,
    ServiceNowSlimArticle,
    format_servicenow_datetime,
)
from onyx.connectors.servicenow.source_operations import (
    KB_CATEGORY_TABLE,
    KB_KNOWLEDGE_BASE_TABLE,
    KB_KNOWLEDGE_TABLE,
    ServiceNowRequestError,
    ServiceNowSourceOperations,
    attach_integration_token_source,
)
from onyx.connectors.servicenow.token_issuer import ensure_token_issuer
from onyx.db.enums import CCPairRole, HierarchyNodeType
from onyx.file_processing.html_utils import parse_html_page_basic
from onyx.indexing.indexing_heartbeat import IndexingHeartbeatInterface
from onyx.utils.logger import setup_logger

if TYPE_CHECKING:
    from onyx.connectors.personal_index.token_source import IntegrationTokenSource

logger = setup_logger()

# A stalled socket must not hold the re-check past the framework's budget.
_ACCESS_CHECK_TIMEOUT_SECONDS: float = 5.0
# The indexed fields come back too: a read ACL on a field blanks it for a
# user who fails the ACL, and that user must not get the content pair's copy.
_ARTICLE_CHECK_FIELDS: str = (
    "sys_id,workflow_state,active,valid_to,short_description,text"
)
_INDEXED_CHECK_FIELDS: tuple[str, ...] = ("short_description", "text")
# The node's name comes back too: the node shows it to every reader, and a
# field ACL blanks it for a user who fails the ACL.
_NODE_NAME_FIELDS: dict[str, str] = {
    KB_KNOWLEDGE_BASE_TABLE: "title",
    KB_CATEGORY_TABLE: "label",
}

# A query date is read in the user's time zone, so the window widens by a day
# each side and the exact bounds are applied to each article.
_QUERY_DAY_MARGIN: timedelta = timedelta(days=1)
# Creation time never changes, so offset paging stays stable while articles
# are edited during the walk. New articles land at the end.
_ORDER_CLAUSE: str = "ORDERBYsys_created_on^ORDERBYsys_id"


class ServiceNowCheckpoint(ConnectorCheckpoint):
    # Knowledge bases still to index, listed on the first run. Each run
    # indexes one.
    knowledge_base_ids: list[str] | None = None


def article_query(
    knowledge_base_ids: list[str],
    start: datetime | None = None,
    end: datetime | None = None,
) -> str:
    clauses: list[str] = [
        f"kb_knowledge_baseIN{','.join(knowledge_base_ids)}",
        f"workflow_state={PUBLISHED_STATE}",
        "active=true",
    ]
    if start is not None:
        low: str = format_servicenow_datetime(start - _QUERY_DAY_MARGIN)
        clauses.append(f"sys_updated_on>={low}")
    if end is not None:
        high: str = format_servicenow_datetime(end + _QUERY_DAY_MARGIN)
        clauses.append(f"sys_updated_on<={high}")
    clauses.append(_ORDER_CLAUSE)
    return "^".join(clauses)


def readable_knowledge_bases(
    ops: ServiceNowSourceOperations, knowledge_base_ids: list[str]
) -> list[ServiceNowKnowledgeBase]:
    """Active knowledge bases in scope that the credential can read."""
    return ops.list_knowledge_bases(sys_ids=knowledge_base_ids or None)


def missing_knowledge_bases(
    ops: ServiceNowSourceOperations, knowledge_base_ids: list[str]
) -> list[str]:
    readable: set[str] = {
        kb.sys_id for kb in readable_knowledge_bases(ops, knowledge_base_ids)
    }
    return [kb_id for kb_id in knowledge_base_ids if kb_id not in readable]


def knowledge_bases_not_found(missing: list[str]) -> ConnectorValidationError:
    return ConnectorValidationError(
        f"ServiceNow knowledge bases not found: {', '.join(missing)}. Check each "
        "sys_id, that the knowledge base is active, and that the credential's "
        "user can read it."
    )


def _today() -> date:
    return datetime.now(tz=timezone.utc).date()


def _article_access(row: dict[str, Any], today: date) -> AccessResult:
    """GRANTED for an article that indexing would index: published, active
    and not past its Valid to date. A retired or expired article the user can
    still read is REVOKED, as pruning would delete it. An indexed field that
    is blank or missing is UNKNOWN: a field ACL can hide it from the user,
    and the stored copy has it."""
    if row.get("workflow_state") != PUBLISHED_STATE or row.get("active") != "true":
        return AccessResult.REVOKED
    if any(not row.get(field) for field in _INDEXED_CHECK_FIELDS):
        return AccessResult.UNKNOWN
    valid_to: str = str(row.get("valid_to") or "")
    if not valid_to:
        return AccessResult.GRANTED
    try:
        expired: bool = date.fromisoformat(valid_to) < today
    except ValueError:
        logger.warning("ServiceNow article Valid to %r is not a date.", valid_to)
        return AccessResult.UNKNOWN
    return AccessResult.REVOKED if expired else AccessResult.GRANTED


def _node_access(row: dict[str, Any], name_field: str) -> AccessResult:
    if row.get("active") != "true":
        return AccessResult.REVOKED
    return AccessResult.GRANTED if row.get(name_field) else AccessResult.UNKNOWN


class ServiceNowConnector(
    CheckpointedConnector[ServiceNowCheckpoint],
    CheckpointedSlimConnector[ServiceNowCheckpoint],
    SlimConnector,
    CredentialsConnector,
    PermissionRecheckConnector,
):
    """Personal index: an admin content pair indexes the articles; each user
    pair lists, with the user's token, the articles that the user can read;
    the re-check asks ServiceNow the same for each search result. Every
    reader gets the content pair's copy."""

    same_content_for_every_reader: ClassVar[bool] = True
    # A user pair lists article ids only
    # (retrieve_slim_docs_from_checkpoint).
    supports_listing_only: ClassVar[bool] = True
    # One copy of an article serves every reader, so an admin credential
    # downloads it.
    requires_content_credential: ClassVar[bool] = True
    recheck_batch_size: ClassVar[int] = 100

    def __init__(
        self,
        base_url: str,
        knowledge_base_ids: list[str] | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.knowledge_base_ids: list[str] = knowledge_base_ids or []
        self._ops: ServiceNowSourceOperations | None = None
        self._template_role: CCPairRole | None = None

    @override
    def set_personal_index_role(self, role: CCPairRole) -> None:
        self._template_role = role

    @property
    def ops(self) -> ServiceNowSourceOperations:
        if self._ops is None:
            raise ConnectorMissingCredentialError("ServiceNow")
        return self._ops

    def load_credentials(self, credentials: dict[str, Any]) -> dict[str, Any] | None:
        raise NotImplementedError("Use set_credentials_provider with this connector.")

    def set_credentials_provider(
        self, credentials_provider: CredentialsProviderInterface
    ) -> None:
        self._ops = ServiceNowSourceOperations(
            credentials_provider=credentials_provider,
            connector_specific_config={"base_url": self.base_url},
        )

    @override
    def set_integration_token_source(
        self, token_source: "IntegrationTokenSource"
    ) -> None:
        """Run as the user of the token, in place of the credential. Raises
        ConnectorValidationError when the token's instance is not
        ``base_url``: the token must not go to another host."""
        ensure_token_issuer(self.base_url, token_source.integration_id)
        self._ops = ServiceNowSourceOperations(
            # Never read: the token source replaces the credential.
            credentials_provider=OnyxStaticCredentialsProvider(
                None, DocumentSource.SERVICENOW.value, {}
            ),
            connector_specific_config={"base_url": self.base_url},
        )
        attach_integration_token_source(self._ops, token_source)

    def _sys_id_of(self, raw_id: str, table: str) -> str | None:
        """The sys_id in an id this connector made for `table` on this
        instance, or None. Only validated ids go into an encoded query: an
        invalid query can return every row."""
        prefix: str = f"{self.base_url}/api/now/table/{table}/"
        if not raw_id.startswith(prefix):
            return None
        sys_id: str = raw_id[len(prefix) :]
        return sys_id if SYS_ID_PATTERN.match(sys_id) else None

    def _check_records(
        self,
        raw_ids: Sequence[str],
        table: str,
        fields: str,
        access: Callable[[dict[str, Any]], AccessResult],
        deadline_monotonic: float | None,
    ) -> dict[str, AccessResult]:
        """A row in the answer gets `access(row)`. A validated id with no row
        is REVOKED: the user cannot read it, or it is gone. A failed batch
        stays UNKNOWN. A refused token raises."""
        results: dict[str, AccessResult] = dict.fromkeys(raw_ids, AccessResult.UNKNOWN)
        raw_ids_by_sys_id: dict[str, list[str]] = {}
        for raw_id in raw_ids:
            sys_id: str | None = self._sys_id_of(raw_id, table)
            if sys_id is None:
                logger.warning(
                    "No ServiceNow %s sys_id of this instance in %s; its access is "
                    "unknown.",
                    table,
                    raw_id,
                )
                continue
            raw_ids_by_sys_id.setdefault(sys_id, []).append(raw_id)
        sys_ids: list[str] = list(raw_ids_by_sys_id)
        for start in range(0, len(sys_ids), self.recheck_batch_size):
            timeout: float = _ACCESS_CHECK_TIMEOUT_SECONDS
            if deadline_monotonic is not None:
                remaining: float = deadline_monotonic - time.monotonic()
                if remaining <= 0:
                    break
                timeout = min(timeout, remaining)
            batch: list[str] = sys_ids[start : start + self.recheck_batch_size]
            try:
                rows = self.ops.read_records(
                    table=table, sys_ids=batch, fields=fields, timeout_seconds=timeout
                )
            except ServiceNowRequestError as error:
                # A 403 for the whole batch is a policy or scope change, not an
                # answer per record: pruning repairs it if it stays.
                logger.warning(
                    "The ServiceNow %s access check of %s records failed: %s",
                    table,
                    len(batch),
                    error,
                )
                continue
            found: dict[str, AccessResult] = {
                str(row.get("sys_id")): access(row) for row in rows
            }
            for sys_id in batch:
                result: AccessResult = found.get(sys_id, AccessResult.REVOKED)
                for raw_id in raw_ids_by_sys_id[sys_id]:
                    results[raw_id] = result
        return results

    @override
    def check_document_access(
        self,
        checks: Sequence[DocumentAccessCheck],
        *,
        deadline_monotonic: float | None = None,
    ) -> dict[str, AccessResult]:
        today: date = _today()
        return self._check_records(
            [check.document_id for check in checks],
            KB_KNOWLEDGE_TABLE,
            _ARTICLE_CHECK_FIELDS,
            lambda row: _article_access(row, today),
            deadline_monotonic,
        )

    @override
    def check_hierarchy_node_access(
        self,
        raw_node_ids: Sequence[str],
        *,
        deadline_monotonic: float | None = None,
    ) -> dict[str, AccessResult]:
        """A knowledge base or category the user can read and that is
        active."""
        results: dict[str, AccessResult] = {}
        for table in (KB_KNOWLEDGE_BASE_TABLE, KB_CATEGORY_TABLE):
            prefix: str = f"{self.base_url}/api/now/table/{table}/"
            ids: list[str] = [i for i in raw_node_ids if i.startswith(prefix)]
            name_field: str = _NODE_NAME_FIELDS[table]
            results.update(
                self._check_records(
                    ids,
                    table,
                    f"sys_id,active,{name_field}",
                    lambda row, name_field=name_field: _node_access(row, name_field),
                    deadline_monotonic,
                )
            )
        for raw_id in raw_node_ids:
            results.setdefault(raw_id, AccessResult.UNKNOWN)
        return results

    def validate_connector_settings(self) -> None:
        """One message names every configured knowledge base the credential
        cannot read. The gateway checks the base URL before its first
        request."""
        if not self.knowledge_base_ids:
            if not readable_knowledge_bases(self.ops, []):
                raise ConnectorValidationError(
                    "The ServiceNow credential reads no active knowledge base."
                )
        else:
            missing: list[str] = missing_knowledge_bases(
                self.ops, self.knowledge_base_ids
            )
            if missing:
                raise knowledge_bases_not_found(missing)
        if self._template_role == CCPairRole.CONTENT:
            self._validate_template_content()

    def _validate_template_content(self) -> None:
        """The content pair's copy of an article goes to every user whose
        token reads the article. Two things on an instance give two readers
        of one article different content: a knowledge block (it has its own
        readers) and a read ACL on a field of the article. The content pair
        refuses an instance that has one, and one where it cannot tell."""
        try:
            if not self.ops.has_admin_role():
                raise ConnectorValidationError(
                    "Onyx could not confirm that every reader of an article sees "
                    "the same content: the content credential's user does not "
                    "have the admin role, so the instance can hide knowledge "
                    "blocks and access controls (ACLs) from it. Use a credential "
                    "with the admin role."
                )
            reads_acls: bool = self.ops.reads_access_controls()
            tables: list[str] | None = self.ops.article_table_names()
            has_blocks: bool = self.ops.has_knowledge_blocks()
            field_acls: list[str] = (
                self.ops.list_article_field_read_acls(tables=tables)
                if tables is not None
                else []
            )
        except ServiceNowRequestError as error:
            raise ConnectorValidationError(
                "Onyx could not confirm that every reader of an article sees the "
                "same content. The content credential must read the knowledge "
                f"blocks and the access controls (ACLs) of the instance: {error}"
            ) from error
        if tables is None:
            raise ConnectorValidationError(
                "Onyx could not confirm that every reader of an article sees the "
                "same content: the content credential cannot read the tables "
                "that extend kb_knowledge (sys_db_object)."
            )
        if not reads_acls:
            raise ConnectorValidationError(
                "Onyx could not confirm that every reader of an article sees the "
                "same content: the content credential reads no access control "
                "(ACL) of the instance. Use a credential with the admin role."
            )
        if has_blocks:
            raise ConnectorValidationError(
                "This ServiceNow instance has knowledge blocks. A block has its "
                "own readers, so two readers of one article can see different "
                "content. A per-user ServiceNow connector cannot index it."
            )
        if field_acls:
            raise ConnectorValidationError(
                "This ServiceNow instance has read access controls (ACLs) on "
                f"article fields: {', '.join(field_acls)}. Two readers of one "
                "article can see different content. A per-user ServiceNow "
                "connector cannot index it."
            )

    def doc_id(self, sys_id: str) -> str:
        return f"{self.base_url}/api/now/table/{KB_KNOWLEDGE_TABLE}/{sys_id}"

    def knowledge_base_node_id(self, sys_id: str) -> str:
        return f"{self.base_url}/api/now/table/{KB_KNOWLEDGE_BASE_TABLE}/{sys_id}"

    def category_node_id(self, sys_id: str) -> str:
        return f"{self.base_url}/api/now/table/{KB_CATEGORY_TABLE}/{sys_id}"

    def _knowledge_base_node(self, kb: ServiceNowKnowledgeBase) -> HierarchyNode:
        return HierarchyNode(
            raw_node_id=self.knowledge_base_node_id(kb.sys_id),
            raw_parent_id=None,
            display_name=kb.title or kb.sys_id,
            node_type=HierarchyNodeType.SPACE,
        )

    def _category_nodes(
        self, kb: ServiceNowKnowledgeBase, categories: list[ServiceNowCategory]
    ) -> list[HierarchyNode]:
        """Parents come before their children. A top-level category's parent
        is the knowledge base. A category under an inactive or unreadable one
        moves up to the knowledge base."""
        by_id: dict[str, ServiceNowCategory] = {c.sys_id: c for c in categories}
        ordered: list[HierarchyNode] = []
        placed: set[str] = set()

        def place(category: ServiceNowCategory, path: set[str]) -> None:
            if category.sys_id in placed:
                return
            parent: ServiceNowCategory | None = by_id.get(category.parent_id)
            # A cycle cannot happen in ServiceNow; the check keeps a bad record
            # from looping.
            if parent is not None and parent.sys_id not in path:
                place(parent, path | {category.sys_id})
            else:
                parent = None
            placed.add(category.sys_id)
            ordered.append(
                HierarchyNode(
                    raw_node_id=self.category_node_id(category.sys_id),
                    raw_parent_id=(
                        self.category_node_id(parent.sys_id)
                        if parent is not None
                        else self.knowledge_base_node_id(kb.sys_id)
                    ),
                    display_name=category.label or category.sys_id,
                    node_type=HierarchyNodeType.FOLDER,
                )
            )

        for category in categories:
            place(category, {category.sys_id})
        return ordered

    def _parent_node_id(
        self, article: ServiceNowSlimArticle, categories: set[str]
    ) -> str:
        if article.kb_category in categories:
            return self.category_node_id(article.kb_category)
        return self.knowledge_base_node_id(article.kb_knowledge_base)

    def _to_document(
        self,
        article: ServiceNowArticle,
        kb: ServiceNowKnowledgeBase,
        categories: dict[str, ServiceNowCategory],
    ) -> Document:
        link: str = f"{self.base_url}/kb_view.do?sys_kb_id={article.sys_id}"
        text: str = parse_html_page_basic(article.text) if article.text else ""
        sections: list[TextSection | ImageSection | TabularSection] = [
            TextSection(link=link, text=text)
        ]
        metadata: dict[str, str | list[str]] = {}
        if article.number:
            metadata["number"] = article.number
        # A template's copy goes to every reader of the article, who may not
        # read the knowledge base or category record that the admin read.
        if self._template_role not in (CCPairRole.USER, CCPairRole.CONTENT):
            metadata["knowledge_base"] = kb.title
            category: ServiceNowCategory | None = categories.get(article.kb_category)
            if category is not None and category.label:
                metadata["category"] = category.label
        title: str = article.short_description or article.number or article.sys_id
        return Document(
            id=self.doc_id(article.sys_id),
            sections=sections,
            source=DocumentSource.SERVICENOW,
            semantic_identifier=title,
            title=title,
            doc_updated_at=article.sys_updated_on,
            doc_created_at=article.sys_created_on,
            metadata=metadata,
            parent_hierarchy_raw_node_id=self._parent_node_id(article, set(categories)),
        )

    def _knowledge_base_documents(
        self,
        kb: ServiceNowKnowledgeBase,
        categories: dict[str, ServiceNowCategory],
        start: datetime | None,
        end: datetime,
    ) -> Iterator[Document]:
        today: date = _today()
        query: str = article_query([kb.sys_id], start, end)
        for articles in self.ops.iterate_articles(query=query):
            for article in articles:
                if start is not None and article.sys_updated_on < start:
                    continue
                if article.sys_updated_on > end:
                    continue
                if article.is_expired(today):
                    continue
                yield self._to_document(article, kb, categories)

    def load_from_checkpoint(
        self,
        start: SecondsSinceUnixEpoch,
        end: SecondsSinceUnixEpoch,
        checkpoint: ServiceNowCheckpoint,
    ) -> CheckpointOutput[ServiceNowCheckpoint]:
        checkpoint = checkpoint.model_copy(deep=True)
        kb: ServiceNowKnowledgeBase | None = self._next_knowledge_base(checkpoint)
        if kb is not None:
            category_list: list[ServiceNowCategory] = self.ops.list_categories(
                knowledge_base_ids=[kb.sys_id]
            )
            yield self._knowledge_base_node(kb)
            yield from self._category_nodes(kb, category_list)
            # A first run starts at the epoch, which needs no date clause.
            yield from self._knowledge_base_documents(
                kb,
                {c.sys_id: c for c in category_list},
                datetime.fromtimestamp(start, tz=timezone.utc) if start > 0 else None,
                datetime.fromtimestamp(end, tz=timezone.utc),
            )
        checkpoint.has_more = bool(checkpoint.knowledge_base_ids)
        return checkpoint

    def _next_knowledge_base(
        self, checkpoint: ServiceNowCheckpoint
    ) -> ServiceNowKnowledgeBase | None:
        """Takes the next readable knowledge base off the checkpoint's queue,
        which the first call fills."""
        # Listed every run, so a knowledge base made inactive while it waited
        # in the queue is skipped.
        readable: dict[str, ServiceNowKnowledgeBase] = {
            kb.sys_id: kb
            for kb in readable_knowledge_bases(self.ops, self.knowledge_base_ids)
        }
        if checkpoint.knowledge_base_ids is None:
            checkpoint.knowledge_base_ids = sorted(readable)
        kb: ServiceNowKnowledgeBase | None = None
        while checkpoint.knowledge_base_ids and kb is None:
            kb = readable.get(checkpoint.knowledge_base_ids.pop(0))
        return kb

    @override
    def retrieve_slim_docs_from_checkpoint(
        self,
        start: SecondsSinceUnixEpoch,  # noqa: ARG002
        end: SecondsSinceUnixEpoch,  # noqa: ARG002
        checkpoint: ServiceNowCheckpoint,
        include_permissions: bool = False,  # noqa: ARG002
    ) -> SlimCheckpointOutput[ServiceNowCheckpoint]:
        """A user pair's listing: one call lists one knowledge base that the
        token reads, its categories, and the ids of its articles that
        indexing would index. It reads no article body.

        A change to user criteria does not change an article's update time,
        so each listing is complete and ``start``/``end`` do not filter it."""
        # A resumed attempt can pass the base checkpoint: the listing then
        # starts again.
        if not isinstance(checkpoint, ServiceNowCheckpoint):
            checkpoint = self.build_dummy_checkpoint()
        checkpoint = checkpoint.model_copy(deep=True)
        kb: ServiceNowKnowledgeBase | None = self._next_knowledge_base(checkpoint)
        if kb is not None:
            categories: list[ServiceNowCategory] = self.ops.list_categories(
                knowledge_base_ids=[kb.sys_id]
            )
            yield self._knowledge_base_node(kb)
            yield from self._category_nodes(kb, categories)
            category_ids: set[str] = {c.sys_id for c in categories}
            today: date = _today()
            for articles in self.ops.iterate_slim_articles(
                query=article_query([kb.sys_id])
            ):
                for article in articles:
                    if article.is_expired(today):
                        continue
                    yield SlimDocumentStub(
                        id=self.doc_id(article.sys_id),
                        parent_hierarchy_raw_node_id=self._parent_node_id(
                            article, category_ids
                        ),
                        doc_created_at=article.sys_created_on,
                    )
        checkpoint.has_more = bool(checkpoint.knowledge_base_ids)
        return checkpoint

    def build_dummy_checkpoint(self) -> ServiceNowCheckpoint:
        return ServiceNowCheckpoint(has_more=True)

    def validate_checkpoint_json(self, checkpoint_json: str) -> ServiceNowCheckpoint:
        return ServiceNowCheckpoint.model_validate_json(checkpoint_json)

    def retrieve_all_slim_docs(
        self,
        start: SecondsSinceUnixEpoch | None = None,  # noqa: ARG002
        end: SecondsSinceUnixEpoch | None = None,  # noqa: ARG002
        callback: IndexingHeartbeatInterface | None = None,
    ) -> GenerateSlimDocumentOutput:
        """Every article indexing would index now. Pruning deletes the rest:
        retired, expired, moved out of scope, or no longer readable."""
        kb_ids: list[str] = sorted(
            kb.sys_id
            for kb in readable_knowledge_bases(self.ops, self.knowledge_base_ids)
        )
        if not kb_ids:
            return
        categories: set[str] = {
            c.sys_id for c in self.ops.list_categories(knowledge_base_ids=kb_ids)
        }
        today: date = _today()
        for articles in self.ops.iterate_slim_articles(query=article_query(kb_ids)):
            # A partial walk would read as deleted articles, so stopping raises.
            if callback is not None and callback.should_stop():
                raise RuntimeError("ServiceNow slim retrieval: stop signal detected")
            yield [
                SlimDocument(
                    id=self.doc_id(article.sys_id),
                    parent_hierarchy_raw_node_id=self._parent_node_id(
                        article, categories
                    ),
                    doc_created_at=article.sys_created_on,
                )
                for article in articles
                if not article.is_expired(today)
            ]
            if callback is not None:
                callback.progress("servicenow_slim_docs", len(articles))
