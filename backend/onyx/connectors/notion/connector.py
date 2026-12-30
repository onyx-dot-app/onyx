import hashlib
import threading
import time
from collections.abc import Generator, Sequence
from concurrent.futures import FIRST_EXCEPTION, Future, ThreadPoolExecutor, wait
from datetime import datetime
from itertools import islice
from typing import TYPE_CHECKING, Any, ClassVar, cast

from pydantic import BaseModel
from typing_extensions import override

from onyx.configs.app_configs import (
    INDEX_BATCH_SIZE,
    NOTION_CONNECTOR_DISABLE_RECURSIVE_PAGE_LOOKUP,
)
from onyx.configs.constants import DocumentSource
from onyx.connectors.credentials_provider import OnyxStaticCredentialsProvider
from onyx.connectors.exceptions import (
    ConnectorValidationError,
    CredentialExpiredError,
    InsufficientPermissionsError,
    UnexpectedValidationError,
)
from onyx.connectors.interfaces import (
    CheckpointedSlimConnector,
    GenerateDocumentsOutput,
    GenerateSlimDocumentOutput,
    LoadConnector,
    NormalizationResult,
    PermissionRecheckConnector,
    PollConnector,
    SecondsSinceUnixEpoch,
    SlimCheckpointOutput,
    SlimConnector,
    SourceApiLimiter,
)
from onyx.connectors.models import (
    ConnectorMissingCredentialError,
    Document,
    HierarchyNode,
    ImageSection,
    SlimDocument,
    SlimDocumentStub,
    TextSection,
)
from onyx.connectors.notion.config import page_id_from_url
from onyx.connectors.notion.models import (
    NotionListingCheckpoint,
    NotionListingPhase,
    NotionSearchObjectType,
    NotionSearchResponse,
)
from onyx.connectors.notion.source_operations import (
    NotionApiError,
    NotionSourceOperations,
    attach_integration_token_source,
    attach_source_api_limiter,
    connection_key,
    uses_user_token,
)
from onyx.connectors.personal_index.models import AccessResult, DocumentAccessCheck
from onyx.db.enums import CCPairRole, HierarchyNodeType
from onyx.indexing.indexing_heartbeat import IndexingHeartbeatInterface
from onyx.utils.batching import batch_generator
from onyx.utils.datetime import datetime_to_utc
from onyx.utils.logger import setup_logger
from onyx.utils.retry_wrapper import retry_builder

if TYPE_CHECKING:
    from onyx.connectors.personal_index.token_source import IntegrationTokenSource

logger = setup_logger()

_MAX_PAGES = 1000
# The most blocks between a page and the page, database or workspace that
# holds it. A deeper chain resolves to the workspace.
_MAX_BLOCK_PARENT_DEPTH = 50
# Notion answers 404 for an object that the token cannot read. A 403 that
# is not restricted_resource (which raises CredentialInvalidError) also
# refuses this one object.
_NO_ACCESS_STATUSES = frozenset({403, 404})
_BAD_REQUEST_STATUS = 400
# The re-check: requests at a time for one user, the socket timeout of one
# request, and the time to answer when the framework gives no deadline. The
# framework abandons a call after PERSONAL_INDEX_RECHECK_BUDGET_S (1.5 s).
_RECHECK_CONCURRENCY = 6
_RECHECK_CALL_TIMEOUT_S = 1.0
_RECHECK_DEFAULT_BUDGET_S = 1.2
# The re-check returns this long before the framework's deadline, so its
# answers arrive in time.
_RECHECK_DEADLINE_MARGIN_S = 0.1
_RATE_LIMIT_STATUSES = frozenset({429, 529})
_REFUSED_ROUTE_STATUSES = frozenset({400, 403, 404})
# After a 429, no re-check of the same connection in this process calls
# Notion until the Retry-After ends. Keyed by a hash of the access token.
_recheck_pauses: dict[str, float] = {}
_recheck_pauses_lock = threading.Lock()

# Search results per listing call (the Notion maximum).
_LISTING_PAGE_SIZE = 100


# TODO: Pages need to have their metadata ingested
class NotionPage(BaseModel):
    """Represents a Notion Page object"""

    id: str
    created_time: str
    last_edited_time: str
    in_trash: bool
    properties: dict[str, Any]
    url: str

    database_name: str | None = None
    parent: dict[str, Any] | None = None


class NotionDataSource(BaseModel):
    """Represents a Notion Data Source within a database."""

    id: str
    name: str = ""


class NotionBlock(BaseModel):
    """Represents a Notion Block object"""

    id: str
    text: str
    # In a plaintext representation of the page, how this block should be joined
    # with the existing text up to this point, separated out from text for clarity
    prefix: str


class BlockReadOutput(BaseModel):
    """Output from reading blocks of a page."""

    blocks: list[NotionBlock]
    child_page_ids: list[str]
    hierarchy_nodes: list[HierarchyNode]
    # Whether any text was found. In slim mode `blocks` is not retained, so this
    # carries the "would the page produce content" signal for the emit predicate.
    has_content: bool = False
    # A database read: its column names, in the order of the first row.
    columns: list[str] = []
    # A template's documents of the databases on the page (headers only).
    database_documents: list[Document] = []


class _ProcessBlock(BaseModel):
    """Work item: expand one child block during iterative `_read_blocks`."""

    result: dict[str, Any]
    parent_block_id: str


class _FinalizeBlock(BaseModel):
    """Work item: emit a block's own database content and text after its subtree.

    `close_id` is the block id to drop from the in-progress ancestor set, or
    None for blocks that were not expanded.
    """

    result: dict[str, Any]
    text: list[str]
    close_id: str | None = None


_BlockWorkItem = _ProcessBlock | _FinalizeBlock


def _is_error_response(error: NotionApiError) -> bool:
    """True for an error status other than a rate limit. Network errors,
    exhausted rate-limit waits and bad success bodies propagate, as they did
    before the gateway."""
    return (
        error.status_code is not None
        and error.status_code >= 400
        and not error.is_rate_limited
    )


def _same_id(left: str | None, right: str | None) -> bool:
    """Notion ids with or without dashes name the same object."""
    if left is None or right is None:
        return False
    return left.replace("-", "").lower() == right.replace("-", "").lower()


def _database_header(title: str, columns: list[str]) -> str:
    """The line that names a database and its columns on a template's page."""
    name = f"Database {title}" if title else "Database"
    return f"{name}: columns {', '.join(columns)}" if columns else name


def _database_document(
    database_id: str,
    title: str,
    header: str,
    *,
    parent_raw_id: str,
    is_slim: bool,
) -> Document:
    """A template's document of a database: its title and columns, never its
    rows. A reader who opens the database sees them; each row is its own
    document with its own access."""
    link = f"https://notion.so/{database_id.replace('-', '')}"
    return Document(
        id=database_id,
        sections=[] if is_slim else [TextSection(link=link, text=header)],
        source=DocumentSource.NOTION,
        semantic_identifier=title or f"Untitled database with ID {database_id}",
        metadata={},
        parent_hierarchy_raw_node_id=parent_raw_id,
    )


class NotionConnector(
    LoadConnector,
    PollConnector,
    SlimConnector,
    CheckpointedSlimConnector[NotionListingCheckpoint],
    PermissionRecheckConnector,
):
    """Notion Page connector that reads all Notion pages
    this integration has been granted access to.

    A personal index user pair runs it on the user's own Notion token
    (``set_integration_token_source``): it then reads only the pages that the
    user shared with Onyx in Notion's page picker.

    Arguments:
        batch_size (int): Number of objects to index in a batch
    """

    def __init__(
        self,
        batch_size: int = INDEX_BATCH_SIZE,
        recursive_index_enabled: bool = not NOTION_CONNECTOR_DISABLE_RECURSIVE_PAGE_LOOKUP,
        root_page_id: str | None = None,
    ) -> None:
        """Initialize with parameters."""
        self.batch_size = batch_size
        self._source_operations: NotionSourceOperations | None = None
        self.indexed_pages: set[str] = set()
        self.root_page_id = (root_page_id or "").strip() or None
        # if enabled, will recursively index child pages as they are found rather
        # relying entirely on the `search` API. We have received reports that the
        # `search` API misses many pages - in those cases, this might need to be
        # turned on. It's not currently known why/when this is required.
        # NOTE: this also removes all benefits polling, since we need to traverse
        # all pages regardless of if they are updated. If the notion workspace is
        # very large, this may not be practical.
        self.recursive_index_enabled = recursive_index_enabled or self.root_page_id

        self.seen_hierarchy_node_raw_ids: set[str] = set()
        self.workspace_id: str | None = None
        self.workspace_name: str | None = None
        self._child_page_parent_map: dict[str, str] = {}
        self._data_source_to_database_map: dict[str, str] = {}
        # Page IDs that are parents of standalone databases (discovered via the search
        # API in _yield_database_hierarchy_nodes). These pages must emit a hierarchy
        # node in _read_pages even if they have no block-detected children, so that the
        # STUB created for them during database upsert gets promoted.
        self._database_parent_page_ids: set[str] = set()
        # The page, database or workspace that holds each block. Pages in a
        # block (a column, a toggle) have a block parent.
        self._block_parent_cache: dict[str, str | None] = {}
        # Listing: parent pages that the user cannot read.
        self._hidden_node_ids: set[str] = set()
        # Personal index template: read only the text that every reader of a
        # page sees (set_personal_index_role).
        self._reader_neutral = False
        # Template: the database objects read in this run, by id; None for a
        # database that Notion does not return.
        self._database_objects: dict[str, dict[str, Any] | None] = {}
        # Listing: the databases that the token reads, by id.
        self._readable_databases: dict[str, NotionPage] = {}
        # Listing: the databases whose document stub the listing yielded.
        self._listed_database_ids: set[str] = set()

    @property
    def source_operations(self) -> NotionSourceOperations:
        if self._source_operations is None:
            raise ConnectorMissingCredentialError("Notion")
        return self._source_operations

    @classmethod
    @override
    def normalize_url(cls, url: str) -> NormalizationResult:
        """Normalize a Notion URL to extract the page ID (UUID format)."""
        return NormalizationResult(
            normalized_url=page_id_from_url(url), use_default=False
        )

    @retry_builder(tries=3, delay=1, backoff=2)
    def _fetch_child_blocks(
        self, block_id: str, cursor: str | None = None
    ) -> dict[str, Any] | None:
        """Fetch all child blocks via the Notion API."""
        try:
            return self.source_operations.get_block_children(
                block_id=block_id, start_cursor=cursor
            )
        except NotionApiError as e:
            if not _is_error_response(e):
                raise
            if e.status_code == 404:
                logger.error(
                    "Unable to access block with ID '%s'. "
                    "This is likely due to the block not being shared "
                    "with the Onyx integration. Exact exception:\n\n%s",
                    block_id,
                    e,
                )
            else:
                logger.exception(
                    "Error fetching blocks with status code %s: %s",
                    e.status_code,
                    e,
                )

            # This can occasionally happen, the reason is unknown and cannot be reproduced on our internal Notion
            # Assuming this will not be a critical loss of data
            return None

    def _fetch_all_child_blocks(self, block_id: str) -> list[dict[str, Any]]:
        """Fetch all child blocks of `block_id` across pagination, in order.

        A `None` response (block not shared with the integration) ends collection.
        """
        results: list[dict[str, Any]] = []
        cursor: str | None = None
        while True:
            data = self._fetch_child_blocks(block_id, cursor)
            if data is None:
                break
            results.extend(data["results"])
            if data["next_cursor"] is None:
                break
            cursor = data["next_cursor"]
        return results

    @retry_builder(tries=3, delay=1, backoff=2)
    def _fetch_page(self, page_id: str) -> NotionPage:
        """Fetch a page from its ID via the Notion API, retry with database if page fetch fails."""
        try:
            page_data = self.source_operations.get_page(page_id=page_id)
        except NotionApiError as e:
            if not _is_error_response(e):
                raise
            logger.warning(
                "Failed to fetch page, trying database for ID '%s'. Exception: %s",
                page_id,
                e,
            )
            return self._fetch_database_as_page(page_id)
        return NotionPage(**page_data)

    @retry_builder(tries=3, delay=1, backoff=2)
    def _fetch_database_as_page(self, database_id: str) -> NotionPage:
        """Attempt to fetch a database as a page.

        Note: As of API 2025-09-03, database objects no longer include
        `properties` (schema moved to individual data sources).
        """
        logger.debug("Fetching database for ID '%s' as a page", database_id)
        try:
            db_data = self.source_operations.get_database(database_id=database_id)
        except NotionApiError as e:
            if _is_error_response(e):
                logger.exception("Error fetching database as page - %s", e)
            raise
        database_name = db_data.get("title")
        database_name = (
            database_name[0].get("text", {}).get("content") if database_name else None
        )

        db_data.setdefault("properties", {})

        return NotionPage(**db_data, database_name=database_name)

    @retry_builder(tries=3, delay=1, backoff=2)
    def _fetch_data_sources_for_database(
        self, database_id: str
    ) -> list[NotionDataSource]:
        """Fetch the list of data sources for a database."""
        logger.debug("Fetching data sources for database '%s'", database_id)
        try:
            db_data = self.source_operations.get_database(database_id=database_id)
        except NotionApiError as e:
            if not _is_error_response(e):
                raise
            if e.status_code in (403, 404):
                logger.error(
                    "Unable to access database with ID '%s'. "
                    "This is likely due to the database not being shared "
                    "with the Onyx integration. Exact exception:\n%s",
                    database_id,
                    e,
                )
                return []
            logger.exception("Error fetching database - %s", e)
            raise

        data_sources = db_data.get("data_sources", [])
        return [
            NotionDataSource(id=ds["id"], name=ds.get("name", ""))
            for ds in data_sources
            if ds.get("id")
        ]

    @retry_builder(tries=3, delay=1, backoff=2)
    def _fetch_data_source(
        self, data_source_id: str, cursor: str | None = None
    ) -> dict[str, Any]:
        """Query a data source via POST /v1/data_sources/{id}/query."""
        try:
            return self.source_operations.query_data_source(
                data_source_id=data_source_id, start_cursor=cursor
            )
        except NotionApiError as e:
            if not _is_error_response(e):
                raise
            if e.status_code in (403, 404):
                logger.error(
                    "Unable to access data source with ID '%s'. "
                    "This is likely due to it not being shared "
                    "with the Onyx integration. Exact exception:\n%s",
                    data_source_id,
                    e,
                )
                return {"results": [], "next_cursor": None}
            logger.exception("Error querying data source - %s", e)
            raise

    @retry_builder(tries=3, delay=1, backoff=2)
    def _fetch_workspace_info(self) -> tuple[str, str]:
        """Fetch workspace ID and name from the bot user endpoint."""
        data = self.source_operations.get_bot_user()
        bot = data.get("bot", {})
        # workspace_id may be in bot object, fallback to user id
        workspace_id = bot.get("workspace_id", data.get("id"))
        workspace_name = bot.get("workspace_name", "Notion Workspace")
        return workspace_id, workspace_name

    def _get_workspace_hierarchy_node(self) -> HierarchyNode | None:
        """Get the workspace hierarchy node, fetching workspace info if needed.

        Returns None if the workspace node has already been yielded.
        """
        if self.workspace_id is None:
            self.workspace_id, self.workspace_name = self._fetch_workspace_info()

        if self.workspace_id in self.seen_hierarchy_node_raw_ids:
            return None

        self.seen_hierarchy_node_raw_ids.add(self.workspace_id)
        return HierarchyNode(
            raw_node_id=self.workspace_id,
            raw_parent_id=None,
            display_name=self.workspace_name or "Notion Workspace",
            link=f"https://notion.so/{self.workspace_id.replace('-', '')}",
            node_type=HierarchyNodeType.WORKSPACE,
        )

    def _get_parent_raw_id(
        self, parent: dict[str, Any] | None, page_id: str | None = None
    ) -> str | None:
        """Get the parent raw ID for hierarchy tracking.

        Returns workspace_id for top-level pages, or the direct parent ID for nested pages.

        Args:
            parent: The parent object from the Notion API
            page_id: The page's own ID, used to look up block_id parents in our cache
        """
        if not parent:
            return self.workspace_id

        parent_type = parent.get("type")

        if parent_type == "workspace":
            return self.workspace_id
        elif parent_type == "block_id":
            # Inline page in a block - resolve to the containing page if we discovered it
            if page_id and page_id in self._child_page_parent_map:
                return self._child_page_parent_map[page_id]
            block_id = parent.get("block_id")
            if block_id:
                return self._resolve_block_parent(block_id)
            return self.workspace_id
        elif parent_type == "data_source_id":
            ds_id = parent.get("data_source_id")
            if ds_id:
                return self._data_source_to_database_map.get(ds_id, self.workspace_id)
        elif parent_type in ["page_id", "database_id"]:
            return parent.get(parent_type)

        return self.workspace_id

    def _resolve_block_parent(self, block_id: str) -> str | None:
        """The page, database or workspace that holds a block: walks up the
        block parents. The content pair and a user's listing resolve the same
        parent this way, whatever order they read the pages in. A block that
        Notion does not show resolves to the workspace."""
        path: list[str] = []
        current = block_id
        resolved: str | None = self.workspace_id
        for _ in range(_MAX_BLOCK_PARENT_DEPTH):
            if current in self._block_parent_cache:
                resolved = self._block_parent_cache[current]
                break
            path.append(current)
            try:
                block = self.source_operations.get_block(block_id=current)
            except NotionApiError as error:
                if error.is_rate_limited or not _is_error_response(error):
                    raise
                logger.warning(
                    "Could not read block '%s' to find its page. Using the "
                    "workspace. Error: %s",
                    current,
                    error,
                )
                break
            parent = block.get("parent") or {}
            if parent.get("type") == "block_id" and parent.get("block_id"):
                current = parent["block_id"]
                continue
            resolved = self._get_parent_raw_id(parent)
            break
        for walked in path:
            self._block_parent_cache[walked] = resolved
        return resolved

    def _maybe_yield_hierarchy_node(
        self,
        raw_node_id: str,
        raw_parent_id: str | None,
        display_name: str,
        link: str | None,
        node_type: HierarchyNodeType,
    ) -> HierarchyNode | None:
        """Create and return a hierarchy node if not already yielded.

        Args:
            raw_node_id: The raw ID of the node
            raw_parent_id: The raw ID of the parent node
            display_name: Human-readable name
            link: URL to the node in Notion
            node_type: Type of hierarchy node

        Returns:
            HierarchyNode if new, None if already yielded
        """
        if raw_node_id in self.seen_hierarchy_node_raw_ids:
            return None
        self.seen_hierarchy_node_raw_ids.add(raw_node_id)
        return HierarchyNode(
            raw_node_id=raw_node_id,
            raw_parent_id=raw_parent_id,
            display_name=display_name,
            link=link,
            node_type=node_type,
        )

    @staticmethod
    def _properties_to_str(properties: dict[str, Any]) -> str:
        """Converts Notion properties to a string"""

        def _recurse_list_properties(inner_list: list[Any]) -> str | None:
            list_properties: list[str | None] = []
            for item in inner_list:
                if item and isinstance(item, dict):
                    list_properties.append(_recurse_properties(item))
                elif item and isinstance(item, list):
                    list_properties.append(_recurse_list_properties(item))
                else:
                    list_properties.append(str(item))
            return (
                ", ".join(
                    [
                        list_property
                        for list_property in list_properties
                        if list_property
                    ]
                )
                or None
            )

        def _recurse_properties(inner_dict: dict[str, Any]) -> str | None:
            sub_inner_dict: dict[str, Any] | list[Any] | str = inner_dict
            while isinstance(sub_inner_dict, dict) and "type" in sub_inner_dict:
                type_name = sub_inner_dict["type"]

                # Notion user objects (people properties, created_by, etc.) have
                # "name" at the same level as "type": "person"/"bot". If we drill
                # into the person/bot sub-dict we lose the name. Capture it here
                # before descending, but skip "title"-type properties where "name"
                # is not the display value we want.
                if (
                    "name" in sub_inner_dict
                    and isinstance(sub_inner_dict["name"], str)
                    and type_name != "title"
                ):
                    return sub_inner_dict["name"]

                sub_inner_dict = sub_inner_dict[type_name]

                if not sub_inner_dict:
                    return None

            # TODO there may be more types to handle here
            if isinstance(sub_inner_dict, list):
                return _recurse_list_properties(sub_inner_dict)
            elif isinstance(sub_inner_dict, str):
                # For some objects the innermost value could just be a string, not sure what causes this
                return sub_inner_dict
            elif isinstance(sub_inner_dict, dict):
                if "name" in sub_inner_dict:
                    return sub_inner_dict["name"]
                if "content" in sub_inner_dict:
                    return sub_inner_dict["content"]
                start = sub_inner_dict.get("start")
                end = sub_inner_dict.get("end")
                if start is not None:
                    if end is not None:
                        return f"{start} - {end}"
                    return start
                elif end is not None:
                    return f"Until {end}"

                if "id" in sub_inner_dict:
                    logger.debug("Skipping Notion object id field property")
                    return None

            logger.debug("Unreadable property from innermost prop: %s", sub_inner_dict)
            return None

        result = ""
        for prop_name, prop in properties.items():
            if not prop or not isinstance(prop, dict):
                continue

            try:
                inner_value = _recurse_properties(prop)
            except Exception as e:
                logger.warning("Error recursing properties for %s: %s", prop_name, e)
                continue
            # Not a perfect way to format Notion database tables but there's no perfect representation
            # since this must be represented as plaintext
            if inner_value:
                result += f"{prop_name}: {inner_value}\t"

        return result

    def _read_pages_from_database(
        self,
        database_id: str,
        database_parent_raw_id: str | None = None,
        database_name: str | None = None,
        is_slim: bool = False,
    ) -> BlockReadOutput:
        """Returns blocks, page IDs, and hierarchy nodes from a database.

        Args:
            database_id: The ID of the database
            database_parent_raw_id: The raw ID of the database's parent (containing page or workspace)
            database_name: The name of the database (from child_database block title)
            is_slim: When True (pruning enumeration), row text is not retained —
                only IDs, hierarchy nodes, and the has_content signal
        """
        result_blocks: list[NotionBlock] = []
        result_pages: list[str] = []
        hierarchy_nodes: list[HierarchyNode] = []
        has_content = False
        columns: list[str] = []

        # Create hierarchy node for this database if not already yielded.
        # Notion URLs omit dashes from UUIDs: https://notion.so/17ab3186873d418fb899c3f6a43f68de
        db_node = self._maybe_yield_hierarchy_node(
            raw_node_id=database_id,
            raw_parent_id=database_parent_raw_id or self.workspace_id,
            display_name=database_name or f"Database {database_id}",
            link=f"https://notion.so/{database_id.replace('-', '')}",
            node_type=HierarchyNodeType.DATABASE,
        )
        if db_node:
            hierarchy_nodes.append(db_node)

        # Discover all data sources under this database, then query each one.
        # Even legacy single-source databases have one entry in the array.
        data_sources = self._fetch_data_sources_for_database(database_id)
        if not data_sources:
            logger.warning(
                "Database '%s' returned zero data sources — "
                "no pages will be indexed from this database.",
                database_id,
            )
        for ds in data_sources:
            self._data_source_to_database_map[ds.id] = database_id
            cursor = None
            while True:
                data = self._fetch_data_source(ds.id, cursor)

                for result in data["results"]:
                    obj_id = result["id"]
                    obj_type = result["object"]
                    if not columns and result.get("properties"):
                        # Each row carries every property of the data source.
                        columns = list(result["properties"])
                    text = self._properties_to_str(result.get("properties", {}))
                    if text:
                        has_content = True
                        if not is_slim:
                            result_blocks.append(
                                NotionBlock(id=obj_id, text=text, prefix="\n")
                            )

                    if not self.recursive_index_enabled:
                        continue

                    if obj_type == "page":
                        logger.debug(
                            "Found page with ID '%s' in database '%s'",
                            obj_id,
                            database_id,
                        )
                        result_pages.append(result["id"])
                    elif obj_type == "database":
                        logger.debug(
                            "Found database with ID '%s' in database '%s'",
                            obj_id,
                            database_id,
                        )
                        nested_db_title = result.get("title", [])
                        nested_db_name = None
                        if nested_db_title and len(nested_db_title) > 0:
                            nested_db_name = (
                                nested_db_title[0].get("text", {}).get("content")
                            )
                        nested_output = self._read_pages_from_database(
                            obj_id,
                            database_parent_raw_id=database_id,
                            database_name=nested_db_name,
                            is_slim=is_slim,
                        )
                        result_pages.extend(nested_output.child_page_ids)
                        hierarchy_nodes.extend(nested_output.hierarchy_nodes)
                        # NOTE: nested blocks/text are intentionally dropped,
                        # matching the full path — so no has_content from nested

                if data["next_cursor"] is None:
                    break

                cursor = data["next_cursor"]

        return BlockReadOutput(
            blocks=result_blocks,
            child_page_ids=result_pages,
            hierarchy_nodes=hierarchy_nodes,
            has_content=has_content,
            columns=columns,
        )

    def _read_blocks(
        self,
        base_block_id: str,
        containing_page_id: str | None = None,
        is_slim: bool = False,
    ) -> BlockReadOutput:
        """Reads all child blocks for the specified block.

        Iterative to avoid overflowing the recursion limit on deeply nested
        trees. `open_block_ids` breaks reference cycles (e.g. synced blocks).

        Args:
            base_block_id: The block ID to read children from
            containing_page_id: The ID of the page that contains this block tree.
                Used to correctly map child pages/databases to their parent page
                rather than intermediate block IDs.
            is_slim: When True (pruning enumeration), traverses identically but
                skips all text collection — only IDs and hierarchy nodes.
        """
        # Constant for the whole traversal; recursion passed it down unchanged.
        page_id = containing_page_id or base_block_id
        result_blocks: list[NotionBlock] = []
        child_pages: list[str] = []
        hierarchy_nodes: list[HierarchyNode] = []
        has_content = False
        database_documents: list[Document] = []

        open_block_ids: set[str] = {base_block_id}

        # A block's "finalize" (its own db content + text) is pushed before its
        # children so descendants emit first, matching the recursive order.
        stack: list[_BlockWorkItem] = [
            _ProcessBlock(result=result, parent_block_id=base_block_id)
            for result in reversed(self._fetch_all_child_blocks(base_block_id))
        ]

        while stack:
            item = stack.pop()

            if isinstance(item, _FinalizeBlock):
                result = item.result
                if item.close_id is not None:
                    open_block_ids.discard(item.close_id)
                    logger.debug("Finished sub-block: %s", item.close_id)
                result_block_id = result["id"]
                result_type = result["type"]
                result_obj = result[result_type]

                if result_type == "child_database":
                    # Extract database name from the child_database block
                    db_title = result_obj.get("title", "")
                    db_output = self._read_pages_from_database(
                        result_block_id,
                        database_parent_raw_id=page_id,
                        database_name=db_title or None,
                        is_slim=is_slim,
                    )
                    # A database on a page often looks like a table, we need to include it for the contents
                    # of the page but the children (cells) should be processed as other Documents
                    hierarchy_nodes.extend(db_output.hierarchy_nodes)
                    # A template leaves the rows out: each row is a page with
                    # its own access, and a reader of this page does not
                    # always read each row. The database gets a document of
                    # its own with its title and columns, which the re-check
                    # shows only to a user who reads the database; each row
                    # stays its own document.
                    if not self._reader_neutral:
                        result_blocks.extend(db_output.blocks)
                        has_content = has_content or db_output.has_content
                    elif self._is_database_of_page(result_block_id, page_id):
                        header = _database_header(db_title, db_output.columns)
                        has_content = True
                        # Only an inline database of this page also puts its
                        # title and columns in the page text: it has the
                        # page's access, so each reader of the page sees them.
                        # A full-page child database can have less access
                        # than the page, and a linked view shows a database
                        # that is somewhere else; the page names neither.
                        if not is_slim and self._is_inline_database(result_block_id):
                            result_blocks.append(
                                NotionBlock(
                                    id=result_block_id, text=header, prefix="\n"
                                )
                            )
                        # Headers only: a template never stores the rows as
                        # a table (TabularSection), because a row can have
                        # its own access.
                        database_documents.append(
                            _database_document(
                                result_block_id,
                                db_title,
                                header,
                                parent_raw_id=page_id,
                                is_slim=is_slim,
                            )
                        )

                    if self.recursive_index_enabled:
                        child_pages.extend(db_output.child_page_ids)

                if item.text:
                    result_blocks.append(
                        NotionBlock(
                            id=result_block_id,
                            text="\n".join(item.text),
                            prefix="\n",
                        )
                    )
                continue

            result = item.result
            parent_block_id = item.parent_block_id
            logger.debug(
                "Found child block for block with ID '%s': %s",
                parent_block_id,
                result,
            )
            result_block_id = result["id"]
            result_type = result["type"]
            result_obj = result[result_type]

            if result_type == "ai_block":
                logger.warning(
                    "Skipping 'ai_block' ('%s') for base block '%s': "
                    "Notion API does not currently support reading AI blocks (as of 24/02/09) "
                    "(discussion: https://github.com/onyx-dot-app/onyx/issues/1053)",
                    result_block_id,
                    parent_block_id,
                )
                continue

            if result_type == "unsupported":
                logger.warning(
                    "Skipping unsupported block type '%s' "
                    "('%s') for base block '%s': "
                    "(discussion: https://github.com/onyx-dot-app/onyx/issues/1230)",
                    result_type,
                    result_block_id,
                    parent_block_id,
                )
                continue

            if result_type == "external_object_instance_page":
                logger.warning(
                    "Skipping 'external_object_instance_page' ('%s') for base block '%s': "
                    "Notion API does not currently support reading external blocks (as of 24/07/03) "
                    "(discussion: https://github.com/onyx-dot-app/onyx/issues/1761)",
                    result_block_id,
                    parent_block_id,
                )
                continue

            if self._reader_neutral and _is_synced_copy(result_type, result_obj):
                # The copy shows the blocks of another page. A reader of this
                # page sees them only with access to that page.
                continue

            text_parts = [
                rich_text["text"]["content"]
                for rich_text in result_obj.get("rich_text", [])
                if "text" in rich_text
            ]

            # table_row blocks store content in "cells" (list of lists of rich
            # text objects), tab-joined per row, rather than "rich_text"
            if "cells" in result_obj:
                text_parts.append(
                    "\t".join(
                        " ".join(
                            rt.get("plain_text", "")
                            for rt in cell
                            if isinstance(rt, dict)
                            and not (
                                self._reader_neutral and rt.get("type") == _MENTION
                            )
                        )
                        for cell in result_obj["cells"]
                    )
                )

            # Slim: record that text exists but don't carry it through the stack
            if is_slim and text_parts:
                has_content = True
                text_parts = []

            will_recurse = False
            if result["has_children"]:
                if result_type == "child_page":
                    # Child pages will not be included at this top level, it will be a separate document.
                    # Track parent page so we can resolve block_id parents later.
                    # Use page_id (not parent_block_id) to ensure we map to the containing page,
                    # not an intermediate block like a toggle or callout.
                    child_pages.append(result_block_id)
                    self._child_page_parent_map[result_block_id] = page_id
                elif result_block_id in open_block_ids:
                    logger.warning(
                        "Cycle detected in Notion block tree at block '%s' "
                        "(already an ancestor in this page); skipping nested traversal.",
                        result_block_id,
                    )
                else:
                    will_recurse = True

            if will_recurse:
                logger.debug("Entering sub-block: %s", result_block_id)
                open_block_ids.add(result_block_id)
                stack.append(
                    _FinalizeBlock(
                        result=result, text=text_parts, close_id=result_block_id
                    )
                )
                stack.extend(
                    _ProcessBlock(result=child, parent_block_id=result_block_id)
                    for child in reversed(self._fetch_all_child_blocks(result_block_id))
                )
            else:
                stack.append(_FinalizeBlock(result=result, text=text_parts))

        return BlockReadOutput(
            blocks=result_blocks,
            child_page_ids=child_pages,
            hierarchy_nodes=hierarchy_nodes,
            has_content=bool(result_blocks) or has_content,
            database_documents=database_documents,
        )

    def _is_database_of_page(self, database_id: str, page_id: str) -> bool:
        """True when ``database_id`` is a database whose parent is the page
        (directly or through blocks of the page). A linked view's block is
        not a database that Notion returns, so it fails closed."""
        database = self._database_object(database_id)
        if database is None:
            return False
        parent = database.get("parent") or {}
        if parent.get("type") == "page_id":
            parent_id = parent.get("page_id")
        elif parent.get("type") == "block_id" and parent.get("block_id"):
            parent_id = self._resolve_block_parent(parent["block_id"])
        else:
            return False
        return _same_id(parent_id, page_id)

    def _is_inline_database(self, database_id: str) -> bool:
        database = self._database_object(database_id)
        return database is not None and database.get("is_inline") is True

    def _database_object(self, database_id: str) -> dict[str, Any] | None:
        """The database object, read once per run. None when Notion does not
        return it."""
        if database_id not in self._database_objects:
            try:
                self._database_objects[database_id] = (
                    self.source_operations.get_database(database_id=database_id)
                )
            except NotionApiError as e:
                if not _is_error_response(e):
                    raise
                logger.info(
                    "Database '%s' is not readable (%s): the page does not name it.",
                    database_id,
                    e.status_code,
                )
                self._database_objects[database_id] = None
        return self._database_objects[database_id]

    def _read_page_title(self, page: NotionPage) -> str | None:
        """Extracts the title from a Notion page"""
        page_title = None
        if hasattr(page, "database_name") and page.database_name:
            return page.database_name
        for prop in page.properties.values():
            if prop["type"] == "title" and len(prop["title"]) > 0:
                title = (
                    _without_mentions(prop["title"])
                    if self._reader_neutral
                    else prop["title"]
                )
                page_title = " ".join([t["plain_text"] for t in title]).strip()
                break

        return page_title

    def _read_pages(
        self,
        pages: list[NotionPage],
        is_slim: bool = False,
    ) -> Generator[Document | HierarchyNode, None, None]:
        """Reads pages for rich text content and generates Documents and HierarchyNodes

        Note that a page which is turned into a "wiki" becomes a database but both top level pages and top level databases
        do not seem to have any properties associated with them.

        Pages that are part of a database can have properties which are like the values of the row in the "database" table
        in which they exist

        This is not clearly outlined in the Notion API docs but it is observable empirically.
        https://developers.notion.com/docs/working-with-page-content
        """
        # Iterative (was recursive `yield from`) to avoid overflowing on deep
        # child-page chains. Child batches pushed in reverse to keep their order.
        # Discovered children are stored as ID batches and only fetched when
        # popped, so the stack never holds full page objects for the whole
        # workspace (a prior source of OOMs on large workspaces).
        stack: list[list[NotionPage] | list[str]] = [pages]
        while stack:
            batch = stack.pop()
            current_pages = [
                self._fetch_page(item) if isinstance(item, str) else item
                for item in batch
                if not (isinstance(item, str) and item in self.indexed_pages)
            ]
            all_child_page_ids: list[str] = []
            for page in current_pages:
                if page.id in self.indexed_pages:
                    logger.debug(
                        "Already indexed page with ID '%s'. Skipping.", page.id
                    )
                    continue

                logger.info("Reading page with ID '%s', with url %s", page.id, page.url)
                block_output = self._read_blocks(page.id, is_slim=is_slim)
                all_child_page_ids.extend(block_output.child_page_ids)

                # okay to mark here since there's no way for this to not succeed
                # without a critical failure
                self.indexed_pages.add(page.id)

                raw_page_title = self._read_page_title(page)
                page_title = raw_page_title or f"Untitled Page with ID {page.id}"
                parent_raw_id = self._get_parent_raw_id(page.parent, page_id=page.id)

                # Yield as a hierarchy node if this page has block-detected children,
                # OR if it was discovered as the parent of a standalone database (in
                # which case a STUB exists for it and needs to be promoted here).
                if (
                    block_output.child_page_ids
                    or block_output.hierarchy_nodes
                    or page.id in self._database_parent_page_ids
                ):
                    hierarchy_node = self._maybe_yield_hierarchy_node(
                        raw_node_id=page.id,
                        raw_parent_id=parent_raw_id,
                        display_name=page_title,
                        link=page.url,
                        node_type=HierarchyNodeType.PAGE,
                    )
                    if hierarchy_node:
                        yield hierarchy_node

                # Yield database hierarchy nodes discovered in this page's blocks
                for db_node in block_output.hierarchy_nodes:
                    yield db_node
                yield from block_output.database_documents

                if is_slim:
                    # Same emit/skip predicate as the full build below; yields a
                    # content-less Document that retrieve_all_slim_docs converts
                    if block_output.has_content or raw_page_title:
                        yield Document(
                            id=page.id,
                            sections=[],
                            source=DocumentSource.NOTION,
                            semantic_identifier=page_title,
                            doc_created_at=datetime_to_utc(
                                datetime.fromisoformat(page.created_time)
                            ),
                            metadata={},
                            parent_hierarchy_raw_node_id=parent_raw_id,
                        )
                    continue

                if not block_output.blocks:
                    if not raw_page_title:
                        logger.warning(
                            "No blocks OR title found for page with ID '%s'. Skipping.",
                            page.id,
                        )
                        continue

                    logger.debug("No blocks found for page with ID '%s'", page.id)
                    """
                    Something like:

                    TITLE

                    PROP1: PROP1_VALUE
                    PROP2: PROP2_VALUE
                    """
                    text = page_title
                    properties = (
                        _reader_neutral_properties(page.properties)
                        if self._reader_neutral
                        else page.properties
                    )
                    if properties:
                        text += "\n\n" + "\n".join(
                            [f"{key}: {value}" for key, value in properties.items()]
                        )
                    sections = [
                        TextSection(
                            link=f"{page.url}",
                            text=text,
                        )
                    ]
                else:
                    sections = [
                        TextSection(
                            link=f"{page.url}#{block.id.replace('-', '')}",
                            text=block.prefix + block.text,
                        )
                        for block in block_output.blocks
                    ]

                yield (
                    Document(
                        id=page.id,
                        sections=cast(list[TextSection | ImageSection], sections),
                        source=DocumentSource.NOTION,
                        semantic_identifier=page_title,
                        doc_updated_at=datetime_to_utc(
                            datetime.fromisoformat(page.last_edited_time)
                        ),
                        doc_created_at=datetime_to_utc(
                            datetime.fromisoformat(page.created_time)
                        ),
                        metadata={},
                        parent_hierarchy_raw_node_id=parent_raw_id,
                    )
                )

            if self.recursive_index_enabled and all_child_page_ids:
                # NOTE: checking if page_id is in self.indexed_pages to prevent extra
                # calls to `_fetch_page` for pages we've already indexed
                child_batches = [
                    [
                        page_id
                        for page_id in child_page_batch_ids
                        if page_id not in self.indexed_pages
                    ]
                    for child_page_batch_ids in batch_generator(
                        all_child_page_ids, batch_size=INDEX_BATCH_SIZE
                    )
                ]
                # Reversed so the first batch (and its subtree) is processed first.
                stack.extend(reversed(child_batches))

    def _yield_database_hierarchy_nodes(
        self,
    ) -> Generator[HierarchyNode | Document, None, None]:
        """Search for all data sources and yield hierarchy nodes for their parent databases.

        This must be called BEFORE page indexing so that database hierarchy nodes
        exist when pages inside databases reference them as parents.

        With the new API, search returns data source objects instead of databases.
        Multiple data sources can share the same parent database, so we use
        database_id as the hierarchy node key and deduplicate via
        _maybe_yield_hierarchy_node.
        """
        search_pages = self.source_operations.iter_search(
            object_type=NotionSearchObjectType.DATA_SOURCE
        )
        for db_res in islice(search_pages, _MAX_PAGES):
            for ds in db_res.results:
                node = self._database_node_for_data_source(ds)
                if node:
                    yield node

    def _map_data_source(self, ds: dict[str, Any]) -> str | None:
        """Maps a data source to its database, so a page in it resolves its
        parent. Returns the database id."""
        db_id = ds.get("parent", {}).get("database_id")
        ds_id = ds.get("id")
        if not db_id or not ds_id:
            return None
        self._data_source_to_database_map[ds_id] = db_id
        return db_id

    def _database_node_for_data_source(
        self, ds: dict[str, Any]
    ) -> HierarchyNode | None:
        """The admin content pair's node of a data source's database, the
        first time the run sees the database. A database that cannot be read
        still gets a node under the workspace. A user's listing uses
        ``_readable_nodes`` instead."""
        db_id = self._map_data_source(ds)
        if db_id is None:
            return None

        try:
            db_page = self._fetch_database_as_page(db_id)
            db_name = db_page.database_name or f"Database {db_id}"
            parent_raw_id = self._get_parent_raw_id(db_page.parent)
            db_url = db_page.url or f"https://notion.so/{db_id.replace('-', '')}"
            # Track page parents so _read_pages can emit their hierarchy nodes
            # even when those pages have no block-detected children.
            db_parent = db_page.parent
            if db_parent and db_parent.get("type") == "page_id" and parent_raw_id:
                self._database_parent_page_ids.add(parent_raw_id)
        except NotionApiError as e:
            if e.is_rate_limited:
                raise
            logger.warning(
                "Could not fetch database '%s', defaulting to workspace root. Error: %s",
                db_id,
                e,
            )
            db_name = f"Database {db_id}"
            parent_raw_id = self.workspace_id
            db_url = f"https://notion.so/{db_id.replace('-', '')}"

        # _maybe_yield_hierarchy_node deduplicates by raw_node_id,
        # so multiple data sources under one database produce one node.
        return self._maybe_yield_hierarchy_node(
            raw_node_id=db_id,
            raw_parent_id=parent_raw_id or self.workspace_id,
            display_name=db_name,
            link=db_url,
            node_type=HierarchyNodeType.DATABASE,
        )

    def _filter_pages_by_time(
        self,
        pages: list[dict[str, Any]],
        start: SecondsSinceUnixEpoch,
        end: SecondsSinceUnixEpoch,
        filter_field: str = "last_edited_time",
    ) -> list[NotionPage]:
        """A helper function to filter out pages outside of a time
        range. This functionality doesn't yet exist in the Notion Search API,
        but when it does, this approach can be deprecated.

        Arguments:
            pages (list[dict]) - Pages to filter
            start (float) - start epoch time to filter from
            end (float) - end epoch time to filter to
            filter_field (str) - the attribute on the page to apply the filter
        """
        filtered_pages: list[NotionPage] = []
        for page in pages:
            timestamp = page[filter_field].replace(".000Z", "+00:00")
            compare_time = datetime.fromisoformat(timestamp).timestamp()
            if compare_time > start and compare_time <= end:
                filtered_pages += [NotionPage(**page)]
        return filtered_pages

    def _recursive_load(self, is_slim: bool = False) -> GenerateDocumentsOutput:
        if self.root_page_id is None or not self.recursive_index_enabled:
            raise RuntimeError(
                "Recursive page lookup is not enabled, but we are trying to recursively load pages. This should never happen."
            )

        # Yield workspace hierarchy node FIRST before any pages
        workspace_node = self._get_workspace_hierarchy_node()
        if workspace_node:
            yield [workspace_node]

        logger.info(
            "Recursively loading pages from Notion based on root page with ID: %s",
            self.root_page_id,
        )
        pages = [self._fetch_page(page_id=self.root_page_id)]
        yield from batch_generator(
            self._read_pages(pages, is_slim=is_slim), self.batch_size
        )

    def load_credentials(self, credentials: dict[str, Any]) -> dict[str, Any] | None:
        self._source_operations = NotionSourceOperations(
            credentials_provider=OnyxStaticCredentialsProvider(
                None, DocumentSource.NOTION.value, credentials
            )
        )
        return None

    @override
    def set_integration_token_source(
        self, token_source: "IntegrationTokenSource"
    ) -> None:
        """Personal index: call Notion with the user's token, in place of
        load_credentials."""
        self._source_operations = NotionSourceOperations(
            # Never read: the token source replaces the credential.
            credentials_provider=OnyxStaticCredentialsProvider(
                None, DocumentSource.NOTION.value, {}
            )
        )
        attach_integration_token_source(self._source_operations, token_source)
        if self.source_api_limiter is not None:
            attach_source_api_limiter(self._source_operations, self.source_api_limiter)

    @override
    def set_source_api_limiter(self, limiter: SourceApiLimiter) -> None:
        """Only a personal index user pair gets a Notion limiter
        (``build_source_api_limiter``)."""
        self.source_api_limiter = limiter
        if self._source_operations is not None:
            attach_source_api_limiter(self._source_operations, limiter)

    @property
    def uses_user_token(self) -> bool:
        """Whether the connector runs on a personal index user's token."""
        return self._source_operations is not None and uses_user_token(
            self._source_operations
        )

    def _load_all_pages(self, is_slim: bool) -> GenerateDocumentsOutput:
        """Shared enumeration behind load_from_state and retrieve_all_slim_docs.

        In slim mode the identical traversal runs, but no content is retained
        and content-less Documents are yielded (converted to SlimDocuments by
        retrieve_all_slim_docs).
        """
        # TODO: remove once Notion search issue is discovered
        if self.recursive_index_enabled and self.root_page_id:
            yield from self._recursive_load(is_slim=is_slim)
            return

        # Yield workspace hierarchy node FIRST before any pages
        workspace_node = self._get_workspace_hierarchy_node()
        if workspace_node:
            yield [workspace_node]

        # Yield database hierarchy nodes BEFORE pages so parent references resolve
        yield from batch_generator(
            self._yield_database_hierarchy_nodes(), self.batch_size
        )

        for db_res in self.source_operations.iter_search(
            object_type=NotionSearchObjectType.PAGE
        ):
            pages = [NotionPage(**page) for page in db_res.results]
            yield from batch_generator(
                self._read_pages(pages, is_slim=is_slim), self.batch_size
            )

    def load_from_state(self) -> GenerateDocumentsOutput:
        """Loads all page data from a Notion workspace.

        Returns:
            list[Document]: list of documents.
        """
        return self._load_all_pages(is_slim=False)

    def retrieve_all_slim_docs(
        self,
        start: SecondsSinceUnixEpoch | None = None,  # noqa: ARG002
        end: SecondsSinceUnixEpoch | None = None,  # noqa: ARG002
        callback: IndexingHeartbeatInterface | None = None,  # noqa: ARG002
    ) -> GenerateSlimDocumentOutput:
        """Used by pruning to enumerate all live page IDs without retaining page
        content in memory. start/end are ignored: pruning needs the full
        universe — time-filtering would prune everything outside the window.

        A personal index user pair lists with search only
        (``retrieve_slim_docs_from_checkpoint``), and reads no blocks.
        """
        if self.uses_user_token:
            yield from self._full_listing()
            return
        for batch in self._load_all_pages(is_slim=True):
            yield [
                item
                if isinstance(item, HierarchyNode)
                else SlimDocument(
                    id=item.id,
                    parent_hierarchy_raw_node_id=item.parent_hierarchy_raw_node_id,
                    doc_created_at=item.doc_created_at,
                )
                for item in batch
            ]

    def _full_listing(self) -> GenerateSlimDocumentOutput:
        checkpoint = self.build_dummy_checkpoint()
        while checkpoint.has_more:
            batch: list[SlimDocument | HierarchyNode] = []
            output = self.retrieve_slim_docs_from_checkpoint(0, 0, checkpoint)
            while True:
                try:
                    item = next(output)
                except StopIteration as stop:
                    checkpoint = stop.value
                    break
                if isinstance(item, (SlimDocument, HierarchyNode)):
                    batch.append(item)
            if batch:
                yield batch

    @override
    def build_dummy_checkpoint(self) -> NotionListingCheckpoint:
        return NotionListingCheckpoint(has_more=True)

    @override
    def validate_checkpoint_json(self, checkpoint_json: str) -> NotionListingCheckpoint:
        return NotionListingCheckpoint.model_validate_json(checkpoint_json)

    @override
    def retrieve_slim_docs_from_checkpoint(
        self,
        start: SecondsSinceUnixEpoch,  # noqa: ARG002
        end: SecondsSinceUnixEpoch,  # noqa: ARG002
        checkpoint: NotionListingCheckpoint,
        include_permissions: bool = False,  # noqa: ARG002
    ) -> SlimCheckpointOutput[NotionListingCheckpoint]:
        """Lists what the token reads, with search only: the workspace, then
        the databases (data source search), then the pages (page search). One
        call reads one search page. A page is a stub with its last edit time.
        A page's parent page gets a node only when the token reads it, so a
        user never claims a node they cannot open.

        Notion has no change feed for new access, so each listing is complete
        and ``start``/``end`` do not filter it. Search is not a complete
        inventory: a page it misses gives the user less access, never more.
        """
        # A resumed attempt can pass the base checkpoint: the listing then
        # starts again.
        if not isinstance(checkpoint, NotionListingCheckpoint):
            checkpoint = self.build_dummy_checkpoint()
        checkpoint = checkpoint.model_copy(deep=True)
        if checkpoint.workspace_id is not None:
            self.workspace_id = checkpoint.workspace_id
        self._data_source_to_database_map.update(checkpoint.data_source_to_database)

        if checkpoint.phase == NotionListingPhase.WORKSPACE:
            workspace_node = self._get_workspace_hierarchy_node()
            if workspace_node:
                yield workspace_node
            checkpoint.workspace_id = self.workspace_id
            checkpoint.phase = NotionListingPhase.DATA_SOURCES
            checkpoint.cursor = None
            return checkpoint

        if checkpoint.phase == NotionListingPhase.DATA_SOURCES:
            response = self._listing_search_page(
                NotionSearchObjectType.DATA_SOURCE, checkpoint
            )
            for ds in response.results:
                db_id = self._map_data_source(ds)
                if db_id is None:
                    continue
                nodes: list[HierarchyNode] = []
                self._readable_nodes(db_id, nodes)
                yield from nodes
                stub = self._database_stub(db_id)
                if stub is not None:
                    yield stub
            checkpoint.data_source_to_database = dict(self._data_source_to_database_map)
            self._next_listing_step(
                checkpoint, response, next_phase=NotionListingPhase.PAGES
            )
            return checkpoint

        if checkpoint.phase == NotionListingPhase.PAGES:
            response = self._listing_search_page(
                NotionSearchObjectType.PAGE, checkpoint
            )
            for result in response.results:
                page = NotionPage(**result)
                if page.in_trash:
                    continue
                parent_raw_id = self._get_parent_raw_id(page.parent, page_id=page.id)
                page_nodes: list[HierarchyNode] = []
                self._readable_nodes(parent_raw_id, page_nodes)
                yield from page_nodes
                # The stub keeps the parent that the content pair stores: a
                # listing-only attempt resolves no stub parent, so it links
                # the user to no node.
                yield SlimDocumentStub(
                    id=page.id,
                    parent_hierarchy_raw_node_id=parent_raw_id,
                    doc_created_at=datetime_to_utc(
                        datetime.fromisoformat(page.created_time)
                    ),
                    doc_updated_at=datetime_to_utc(
                        datetime.fromisoformat(page.last_edited_time)
                    ),
                )
            self._next_listing_step(
                checkpoint, response, next_phase=NotionListingPhase.DONE
            )
            return checkpoint

        checkpoint.has_more = False
        return checkpoint

    def _database_stub(self, database_id: str) -> SlimDocumentStub | None:
        """The user's claim on the document of a database that the token
        reads (a template stores one for a database on a page), once."""
        database = self._readable_databases.get(database_id)
        if (
            not self._reader_neutral
            or database is None
            or database_id in self._listed_database_ids
        ):
            return None
        self._listed_database_ids.add(database_id)
        return SlimDocumentStub(
            id=database_id,
            parent_hierarchy_raw_node_id=self._get_parent_raw_id(
                database.parent, page_id=database_id
            ),
            doc_created_at=datetime_to_utc(
                datetime.fromisoformat(database.created_time)
            ),
            doc_updated_at=datetime_to_utc(
                datetime.fromisoformat(database.last_edited_time)
            ),
        )

    def _listing_search_page(
        self, object_type: NotionSearchObjectType, checkpoint: NotionListingCheckpoint
    ) -> NotionSearchResponse:
        """One search page from the checkpoint's cursor. Notion refuses a
        cursor that is too old (400): the phase then starts again."""
        try:
            return next(
                self.source_operations.iter_search(
                    object_type=object_type,
                    page_size=_LISTING_PAGE_SIZE,
                    start_cursor=checkpoint.cursor,
                )
            )
        except NotionApiError as error:
            if checkpoint.cursor is None or error.status_code != _BAD_REQUEST_STATUS:
                raise
            logger.warning(
                "Notion refused the search cursor of the %s listing. The phase "
                "starts again. Error: %s",
                object_type.value,
                error,
            )
        checkpoint.cursor = None
        return next(
            self.source_operations.iter_search(
                object_type=object_type, page_size=_LISTING_PAGE_SIZE
            )
        )

    @staticmethod
    def _next_listing_step(
        checkpoint: NotionListingCheckpoint,
        response: NotionSearchResponse,
        *,
        next_phase: NotionListingPhase,
    ) -> None:
        if response.has_more and response.next_cursor:
            checkpoint.cursor = response.next_cursor
            return
        checkpoint.cursor = None
        checkpoint.phase = next_phase
        if next_phase == NotionListingPhase.DONE:
            checkpoint.has_more = False

    def _readable_nodes(
        self, raw_id: str | None, nodes: list[HierarchyNode], depth: int = 0
    ) -> None:
        """A user's listing: adds to ``nodes`` the node of the page or
        database ``raw_id`` and of each ancestor above it, up to the first
        one that the token cannot read. Each node comes after its parent and
        keeps its real parent id. The user never claims a node they cannot
        open: a refusal (403, 404) or the trash hides a node, and any other
        error raises, so the attempt retries."""
        if (
            raw_id is None
            or raw_id == self.workspace_id
            or depth >= _MAX_BLOCK_PARENT_DEPTH
            or raw_id in self._hidden_node_ids
            or raw_id in self.seen_hierarchy_node_raw_ids
        ):
            return
        is_database = raw_id in self._data_source_to_database_map.values()
        try:
            obj = (
                self._fetch_database_as_page(raw_id)
                if is_database
                else NotionPage(**self.source_operations.get_page(page_id=raw_id))
            )
        except NotionApiError as error:
            if error.status_code not in _NO_ACCESS_STATUSES:
                raise
            # Not shared with the token (or a database that is not listed).
            self._hidden_node_ids.add(raw_id)
            return
        if obj.in_trash:
            self._hidden_node_ids.add(raw_id)
            return
        parent_id = self._get_parent_raw_id(obj.parent, page_id=obj.id)
        self._readable_nodes(parent_id, nodes, depth + 1)
        if is_database:
            self._readable_databases[raw_id] = obj
            display_name = obj.database_name or f"Database {raw_id}"
            node_type = HierarchyNodeType.DATABASE
        else:
            display_name = (
                self._read_page_title(obj) or f"Untitled Page with ID {raw_id}"
            )
            node_type = HierarchyNodeType.PAGE
        node = self._maybe_yield_hierarchy_node(
            raw_node_id=raw_id,
            raw_parent_id=parent_id or self.workspace_id,
            display_name=display_name,
            link=obj.url or f"https://notion.so/{raw_id.replace('-', '')}",
            node_type=node_type,
        )
        if node:
            nodes.append(node)

    def poll_source(
        self, start: SecondsSinceUnixEpoch, end: SecondsSinceUnixEpoch
    ) -> GenerateDocumentsOutput:
        """Uses the Notion search API to fetch updated pages
        within a time period.
        Unfortunately the search API doesn't yet support filtering by times,
        so until they add that, we're just going to page through results until,
        we reach ones that are older than our search criteria.
        """
        # TODO: remove once Notion search issue is discovered
        if self.recursive_index_enabled and self.root_page_id:
            yield from self._recursive_load()
            return

        # Yield workspace hierarchy node FIRST before any pages
        workspace_node = self._get_workspace_hierarchy_node()
        if workspace_node:
            yield [workspace_node]

        # Yield database hierarchy nodes BEFORE pages so parent references resolve.
        # We yield all databases without time filtering because a page's parent
        # database might not have been edited even if the page was.
        yield from batch_generator(
            self._yield_database_hierarchy_nodes(), self.batch_size
        )

        for db_res in self.source_operations.iter_search(
            object_type=NotionSearchObjectType.PAGE, sort_by_last_edited=True
        ):
            pages = self._filter_pages_by_time(
                db_res.results, start, end, filter_field="last_edited_time"
            )
            if not pages:
                break
            yield from batch_generator(self._read_pages(pages), self.batch_size)

    # ---------------------------------------------------------- re-check

    # A template reads only the text that every reader of a page sees
    # (set_personal_index_role).
    same_content_for_every_reader: ClassVar[bool] = True
    # A user pair lists with search only (retrieve_slim_docs_from_checkpoint).
    supports_listing_only: ClassVar[bool] = True
    # A user's sign-in reads only the pages that the user chose in Notion's
    # page picker, so an admin content credential downloads the content.
    requires_content_credential: ClassVar[bool] = True
    # Notion search shows a new share after a delay.
    second_listing_after_s: ClassVar[int | None] = 60 * 60

    @override
    def set_personal_index_role(self, role: CCPairRole) -> None:
        self._reader_neutral = role in (CCPairRole.USER, CCPairRole.CONTENT)

    @override
    def personal_index_workspace(self) -> str | None:
        """The workspace of the token (``users/me``). None when Notion gives
        no workspace for it."""
        workspace_id = (self.source_operations.get_bot_user().get("bot") or {}).get(
            "workspace_id"
        )
        return workspace_id if isinstance(workspace_id, str) else None

    recheck_batch_size: ClassVar[int] = 100

    @override
    def check_document_access(
        self,
        checks: Sequence[DocumentAccessCheck],
        *,
        deadline_monotonic: float | None = None,
    ) -> dict[str, AccessResult]:
        """Asks Notion, with the user's token, whether the user still reads
        each page (a database read as a page too). One GET for each: Notion
        has no batch read. See ``_check_objects``."""
        return self._check_objects(
            [check.document_id for check in checks], deadline_monotonic
        )

    @override
    def check_hierarchy_node_access(
        self,
        raw_node_ids: Sequence[str],
        *,
        deadline_monotonic: float | None = None,
    ) -> dict[str, AccessResult]:
        """A page or database node is checked as a document. The workspace
        node is GRANTED when the token's workspace is that workspace."""
        return self._check_objects(
            list(raw_node_ids), deadline_monotonic, include_workspace=True
        )

    def _check_objects(
        self,
        object_ids: list[str],
        deadline_monotonic: float | None,
        *,
        include_workspace: bool = False,
    ) -> dict[str, AccessResult]:
        """Up to ``_RECHECK_CONCURRENCY`` requests at a time, each with a short
        timeout, no retry and no limiter wait. Returns before the deadline
        with the answers it has: a missing id counts as UNKNOWN. The first
        429 stops new requests and pauses this connection in the process for
        the Retry-After. A refused token raises CredentialExpiredError or
        CredentialInvalidError. Nothing is GRANTED unless Notion returns the
        object to this token, not in the trash."""
        deadline = (
            deadline_monotonic - _RECHECK_DEADLINE_MARGIN_S
            if deadline_monotonic is not None
            else time.monotonic() + _RECHECK_DEFAULT_BUDGET_S
        )
        unique_ids = list(dict.fromkeys(object_ids))
        if not unique_ids:
            return {}
        pause_key = self._recheck_pause_key()
        if _paused(pause_key):
            return {}
        workspace_id = self._recheck_workspace_id() if include_workspace else None

        results: dict[str, AccessResult] = {}
        stop = threading.Event()

        def check_one(object_id: str) -> None:
            if stop.is_set() or time.monotonic() >= deadline:
                return
            if object_id == workspace_id:
                results[object_id] = AccessResult.GRANTED
                return
            try:
                results[object_id] = self._object_access(object_id, deadline)
            except NotionApiError as error:
                if error.status_code in _RATE_LIMIT_STATUSES:
                    stop.set()
                    _pause(pause_key, error.retry_after_seconds)
                    return
                results[object_id] = _access_from_error(object_id, error)

        executor = ThreadPoolExecutor(
            max_workers=min(_RECHECK_CONCURRENCY, len(unique_ids)),
            thread_name_prefix="notion-recheck",
        )
        try:
            futures: list[Future[None]] = [
                executor.submit(check_one, object_id) for object_id in unique_ids
            ]
            done, _ = wait(
                futures,
                timeout=max(0.0, deadline - time.monotonic()),
                return_when=FIRST_EXCEPTION,
            )
            for future in done:
                # A refused token: the pair shows Reconnect.
                error = future.exception()
                if error is not None:
                    raise error
        finally:
            stop.set()
            executor.shutdown(wait=False, cancel_futures=True)
        # Copy under the GIL: threads past the deadline may still write.
        return dict(results)

    def _object_access(self, object_id: str, deadline: float) -> AccessResult:
        """GET the object as a block: a page is a ``child_page`` block and a
        database a ``child_database`` block. If the blocks route refuses the
        id (400, 403, 404), the page route and then the database route answer
        before the object counts as REVOKED [unverified: whether the blocks
        route takes every page and database, live check L6]. Other errors
        raise to the caller."""
        ops = self.source_operations
        routes = (
            lambda timeout: ops.get_block(
                block_id=object_id, fast=True, timeout_s=timeout
            ),
            lambda timeout: ops.get_page(
                page_id=object_id, fast=True, timeout_s=timeout
            ),
            lambda timeout: ops.get_database(
                database_id=object_id, fast=True, timeout_s=timeout
            ),
        )
        for index, read in enumerate(routes):
            try:
                obj = read(_call_timeout(deadline))
            except NotionApiError as error:
                refused = error.status_code in _REFUSED_ROUTE_STATUSES
                if refused and index < len(routes) - 1:
                    continue
                raise
            if obj.get("in_trash") or obj.get("archived"):
                return AccessResult.REVOKED
            return AccessResult.GRANTED
        raise RuntimeError("Bug: the re-check read no route.")

    def _recheck_workspace_id(self) -> str | None:
        """The token's workspace (``users/me``), for the workspace node. None
        when Notion does not answer in time: the node stays UNKNOWN."""
        if self.workspace_id is not None:
            return self.workspace_id
        try:
            me = self.source_operations.get_bot_user(fast=True)
        except NotionApiError as error:
            logger.warning("Could not read the Notion workspace: %s", error)
            return None
        workspace_id = (me.get("bot") or {}).get("workspace_id")
        self.workspace_id = workspace_id if isinstance(workspace_id, str) else None
        return self.workspace_id

    def _recheck_pause_key(self) -> str:
        return hashlib.sha256(
            connection_key(self.source_operations).encode()
        ).hexdigest()

    def validate_connector_settings(self) -> None:
        if self._source_operations is None:
            raise ConnectorMissingCredentialError("Notion credentials not loaded.")

        try:
            if self.root_page_id:
                self._source_operations.get_page(page_id=self.root_page_id)
            else:
                next(
                    self._source_operations.iter_search(
                        object_type=NotionSearchObjectType.PAGE, page_size=1
                    ),
                    None,
                )

        except NotionApiError as api_err:
            status_code = api_err.status_code

            if status_code == 401:
                raise CredentialExpiredError(
                    "Notion credential appears to be invalid or expired (HTTP 401)."
                )
            elif status_code == 403:
                raise InsufficientPermissionsError(
                    "Your Notion token does not have sufficient permissions (HTTP 403)."
                )
            elif status_code == 404:
                # Typically means resource not found or not shared. Could be root_page_id is invalid.
                raise ConnectorValidationError(
                    "Notion resource not found or not shared with the integration (HTTP 404)."
                )
            elif status_code == 429:
                # Transient: must not pause a valid connector.
                raise UnexpectedValidationError(
                    "Validation failed due to Notion rate-limits being exceeded (HTTP 429). Please try again later."
                ) from api_err
            else:
                raise UnexpectedValidationError(
                    f"Unexpected Notion HTTP error (status={status_code}): {api_err}"
                ) from api_err

        except ConnectorValidationError:
            # A refused personal index token: the pair shows Reconnect.
            raise
        except Exception as exc:
            raise UnexpectedValidationError(
                f"Unexpected error during Notion settings validation: {exc}"
            )


if __name__ == "__main__":
    import os

    root_page_id = os.environ.get("NOTION_ROOT_PAGE_ID")
    connector = NotionConnector(root_page_id=root_page_id)
    connector.load_credentials(
        {"notion_integration_token": os.environ.get("NOTION_INTEGRATION_TOKEN")}
    )
    document_batches = connector.load_from_state()
    for doc_batch in document_batches:
        for doc in doc_batch:
            print(doc)


# Property types whose value belongs to the page itself. A template leaves
# out every other type (rollup, relation, formula, a new Notion type): a
# reader of the page sees such a value only with access to other pages.
_OWN_PROPERTY_TYPES = frozenset(
    {
        "title",
        "rich_text",
        "number",
        "select",
        "multi_select",
        "status",
        "date",
        "checkbox",
        "url",
        "email",
        "phone_number",
        "created_time",
        "last_edited_time",
    }
)
_MENTION = "mention"


def _is_synced_copy(block_type: str, block: dict[str, Any]) -> bool:
    """A ``synced_block`` that shows the blocks of an original elsewhere. The
    original has ``synced_from: null``."""
    return block_type == "synced_block" and block.get("synced_from") is not None


def _without_mentions(rich_text: list[Any]) -> list[Any]:
    """A mention's text is the name of another object, which not every
    reader of this page sees."""
    return [
        item
        for item in rich_text
        if not (isinstance(item, dict) and item.get("type") == _MENTION)
    ]


def _reader_neutral_properties(properties: dict[str, Any]) -> dict[str, Any]:
    """The properties whose value every reader of the page sees, without the
    mentions in their text."""
    neutral: dict[str, Any] = {}
    for key, value in properties.items():
        if not isinstance(value, dict):
            continue
        value_type = value.get("type")
        if value_type not in _OWN_PROPERTY_TYPES:
            continue
        if isinstance(value.get(value_type), list):
            value = {**value, value_type: _without_mentions(value[value_type])}
        neutral[key] = value
    return neutral


def _access_from_error(object_id: str, error: NotionApiError) -> AccessResult:
    """A refusal of one object (403 that is not restricted_resource, 404) is
    REVOKED: Notion answers 404 both for a deleted page and for one that is
    not shared with the token. Anything else is UNKNOWN."""
    if error.status_code in _NO_ACCESS_STATUSES:
        return AccessResult.REVOKED
    logger.info(
        "Notion re-check of '%s' has no answer (HTTP %s, %s).",
        object_id,
        error.status_code,
        error.code,
    )
    return AccessResult.UNKNOWN


def _paused(key: str) -> bool:
    with _recheck_pauses_lock:
        until = _recheck_pauses.get(key)
        if until is None:
            return False
        if time.monotonic() >= until:
            del _recheck_pauses[key]
            return False
        return True


def _pause(key: str, retry_after_seconds: float | None) -> None:
    seconds = retry_after_seconds if retry_after_seconds is not None else 1.0
    with _recheck_pauses_lock:
        _recheck_pauses[key] = max(
            _recheck_pauses.get(key, 0.0), time.monotonic() + seconds
        )


def _call_timeout(deadline: float) -> float:
    """The socket timeout of one re-check request. A request past the
    deadline gets the shortest one: its answer is not used."""
    return max(0.05, min(_RECHECK_CALL_TIMEOUT_S, deadline - time.monotonic()))
