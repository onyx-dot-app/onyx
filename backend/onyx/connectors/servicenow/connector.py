"""ServiceNow Knowledge: published articles of the knowledge bases the
credential can read, with knowledge bases and categories as folders.

Access is the connector's access type (public or groups). ServiceNow user
criteria are not synced, so a group connector needs an admin to pick the
Onyx groups that match the knowledge bases.
"""

from collections.abc import Iterator
from datetime import date, datetime, timedelta, timezone
from typing import Any

from onyx.configs.constants import DocumentSource
from onyx.connectors.exceptions import ConnectorValidationError
from onyx.connectors.interfaces import (
    CheckpointedConnector,
    CheckpointOutput,
    CredentialsConnector,
    CredentialsProviderInterface,
    GenerateSlimDocumentOutput,
    SecondsSinceUnixEpoch,
    SlimConnector,
)
from onyx.connectors.models import (
    ConnectorCheckpoint,
    ConnectorMissingCredentialError,
    Document,
    HierarchyNode,
    ImageSection,
    SlimDocument,
    TabularSection,
    TextSection,
)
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
    ServiceNowSourceOperations,
)
from onyx.db.enums import HierarchyNodeType
from onyx.file_processing.html_utils import parse_html_page_basic
from onyx.indexing.indexing_heartbeat import IndexingHeartbeatInterface
from onyx.utils.logger import setup_logger

logger = setup_logger()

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


class ServiceNowConnector(
    CheckpointedConnector[ServiceNowCheckpoint],
    SlimConnector,
    CredentialsConnector,
):
    def __init__(
        self,
        base_url: str,
        knowledge_base_ids: list[str] | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.knowledge_base_ids: list[str] = knowledge_base_ids or []
        self._ops: ServiceNowSourceOperations | None = None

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

    def validate_connector_settings(self) -> None:
        """One message names every configured knowledge base the credential
        cannot read. The gateway checks the base URL before its first
        request."""
        if not self.knowledge_base_ids:
            if not readable_knowledge_bases(self.ops, []):
                raise ConnectorValidationError(
                    "The ServiceNow credential reads no active knowledge base."
                )
            return
        missing: list[str] = missing_knowledge_bases(self.ops, self.knowledge_base_ids)
        if missing:
            raise knowledge_bases_not_found(missing)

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
        metadata: dict[str, str | list[str]] = {"knowledge_base": kb.title}
        if article.number:
            metadata["number"] = article.number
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
