import json
import logging
import time
from collections import Counter
from collections.abc import Iterator
from contextlib import AbstractContextManager, nullcontext
from datetime import datetime, timezone
from http import HTTPStatus
from typing import Any, Generic, NoReturn, TypeVar

from opensearchpy import (
    ConnectionTimeout,
    NotFoundError,
    OpenSearch,
    TransportError,
    Urllib3AWSV4SignerAuth,
)
from opensearchpy.helpers import bulk
from opensearchpy.helpers.errors import BulkIndexError
from pydantic import BaseModel

from onyx.configs.app_configs import (
    DEFAULT_OPENSEARCH_CLIENT_TIMEOUT_S,
    OPENSEARCH_ADMIN_PASSWORD,
    OPENSEARCH_ADMIN_USERNAME,
    OPENSEARCH_AUTH_METHOD,
    OPENSEARCH_AWS_REGION,
    OPENSEARCH_AWS_SERVICE,
    OPENSEARCH_CA_CERTS,
    OPENSEARCH_CLIENT_CERT,
    OPENSEARCH_CLIENT_KEY,
    OPENSEARCH_HOST,
    OPENSEARCH_INDEX_PREFIX,
    OPENSEARCH_REST_API_PORT,
    OPENSEARCH_USE_SSL,
    OPENSEARCH_VERIFY_CERTS,
    PIT_KEEP_ALIVE,
)
from onyx.configs.constants import OpenSearchAuthMethod
from onyx.document_index.interfaces import ContentMatchKey, TenantState
from onyx.document_index.opensearch.constants import (
    DEFAULT_MAX_CHUNK_SIZE,
    DOCUMENT_ID_AGGREGATION_NAME,
    DOCUMENT_ID_AGGREGATION_SOURCE,
    RESOURCE_CHECK_TIMEOUT_SECONDS,
    OpenSearchSearchType,
)
from onyx.document_index.opensearch.models import (
    NodeMemoryStats,
    NodesMemoryStats,
    NodesResourceStats,
    NodeVectorBytes,
    VectorNodeStats,
    VectorResourceStats,
)
from onyx.document_index.opensearch.schema import (
    CHUNK_INDEX_FIELD_NAME,
    CONTENT_VECTOR_FIELD_NAME,
    DOCUMENT_ID_FIELD_NAME,
    MAX_CHUNK_SIZE_FIELD_NAME,
    TENANT_ID_FIELD_NAME,
    TITLE_VECTOR_FIELD_NAME,
    DocumentChunk,
    DocumentChunkWithoutVectors,
    get_opensearch_doc_chunk_id,
)
from onyx.document_index.opensearch.search import DEFAULT_OPENSEARCH_MAX_RESULT_WINDOW
from onyx.server.metrics.opensearch_search import (
    observe_opensearch_search,
    record_opensearch_search_error,
    track_opensearch_search,
)
from onyx.utils.fleet_telemetry import emit_stage_counter
from onyx.utils.logger import setup_logger
from onyx.utils.timing import log_function_time
from shared_configs.contextvars import INDEX_ATTEMPT_INFO_CONTEXTVAR

CLIENT_THRESHOLD_TO_LOG_SLOW_SEARCH_MS = 2000
DEFAULT_INDEX_SETTINGS_TIMEOUT_S = 15

_RETRYABLE_UPDATE_ERROR_TYPES = (
    "already_closed_exception",
    "search_phase_execution_exception",
)


logger = setup_logger(__name__)

# Lucene vector files: float32 vectors, HNSW graph, scalar and binary quantized vectors.
_VECTOR_FILE_EXTENSIONS: tuple[str, ...] = ("vec", "vex", "veq", "veb")


def _file_size(sizes: dict[str, Any], ext: str) -> int:
    return int(sizes.get(ext, {}).get("size_in_bytes", 0))


# What an AWS domain in Elasticsearch compatibility mode reports as its version.
ELASTICSEARCH_COMPATIBILITY_VERSION = "7.10.2"


def _major_minor(version: str) -> tuple[int, int]:
    major, minor = version.split(".")[:2]
    return int(major), int(minor)


def vector_usage_percent(vector_bytes: int, file_cache_bytes: int) -> float:
    """Vector bytes as a share of the file cache.

    A node with vectors but no file cache (memory at or below the heap) reads
    every vector from disk, so it counts as 100%.
    """
    if file_cache_bytes <= 0:
        return 100.0 if vector_bytes > 0 else 0.0
    return 100 * vector_bytes / file_cache_bytes


# One update-by-query can touch thousands of chunks, so it gets longer than the
# client's default request timeout.
_UPDATE_BY_QUERY_TIMEOUT_S = 5 * 60
_DELETE_BY_QUERY_MAX_PASSES = 5
# Set the logging level to WARNING to ignore INFO and DEBUG logs from
# opensearch. By default it emits INFO-level logs for every request.
# The opensearch-py library uses "opensearch" as the logger name for HTTP
# requests (see opensearchpy/connection/base.py)
opensearch_logger = logging.getLogger("opensearch")
opensearch_logger.setLevel(logging.WARNING)


SchemaDocumentModel = TypeVar("SchemaDocumentModel")


def _report_written_chunks(written: int, failed: int, started: float) -> None:
    """Fleet telemetry for one bulk write made for an index attempt."""
    context: tuple[int, int] | None = INDEX_ATTEMPT_INFO_CONTEXTVAR.get()
    if context is not None:
        emit_stage_counter(
            context[1],
            "write",
            {"write_chunks": written, "write_errors": max(0, failed)},
            duration_ms=max(0, int((time.monotonic() - started) * 1000)),
        )


def _raise_on_shard_failures(result: dict[str, Any]) -> None:
    """OpenSearch returns partial results when a shard fails. Exhaustive
    listings and counts must not take a partial result as complete."""
    shards: dict[str, Any] = result.get("_shards", {})
    if shards.get("failed", 0):
        raise RuntimeError(f"Search hit shard failures ({shards}).")


class SearchHit(BaseModel, Generic[SchemaDocumentModel]):
    """Represents a hit from OpenSearch in response to a query.

    Templated on the specific document model as defined by a schema.
    """

    model_config = {"frozen": True}

    # The document chunk source retrieved from OpenSearch.
    document_chunk: SchemaDocumentModel
    # The match score for the document chunk as calculated by OpenSearch. Only
    # relevant for "fuzzy searches"; this will be None for direct queries where
    # score is not relevant like direct retrieval on ID.
    score: float | None = None
    # Maps schema property name to a list of highlighted snippets with match
    # terms wrapped in tags (e.g. "something <hi>keyword</hi> other thing").
    match_highlights: dict[str, list[str]] = {}
    # Score explanation from OpenSearch when "explain": true is set in the
    # query. Contains detailed breakdown of how the score was calculated.
    explanation: dict[str, Any] | None = None


class ChunkKeySearchHit(BaseModel):
    """A search hit identified by its doc values instead of its stored source."""

    model_config = {"frozen": True}

    document_id: str
    chunk_index: int
    max_chunk_size: int
    score: float | None = None


class DocumentIdPage(BaseModel):
    """One page of a composite aggregation over document IDs."""

    document_ids: list[str]
    # The start of the next page. None after an empty page; a page shorter
    # than the requested size is the last one.
    after_document_id: str | None


class IndexInfo(BaseModel):
    """
    Represents information about an OpenSearch index.
    """

    model_config = {"frozen": True}

    name: str
    health: str
    status: str
    num_primary_shards: str
    num_replica_shards: str
    docs_count: str
    docs_deleted: str
    created_at: str
    total_size: str
    primary_shards_size: str


class OpenSearchUpdateError(Exception):
    """
    An error occurred when updating one or more OpenSearch document chunks which
    was caught by OpenSearchIndexClient. This exception is not exhaustive of all
    exceptions update calls can raise.
    """


class OpenSearchIndexError(Exception):
    """
    An error occurred when indexing one or more OpenSearch document chunks which
    was caught by OpenSearchIndexClient. This exception is not exhaustive of all
    exceptions index calls can raise.
    """


class OpenSearchDocumentMissingError(Exception):
    """Target chunks don't exist on an _update (404) and the caller opted to
    surface this rather than fail (reindex port: doc not in FUTURE yet)."""

    def __init__(
        self,
        missing_chunk_ids: list[str],
        missing_document_ids: list[str] | None = None,
    ) -> None:
        self.missing_chunk_ids = missing_chunk_ids
        # Only the layer that built the chunk ids knows the doc mapping; the
        # client raises with chunks only and the index layer fills doc ids in.
        self.missing_document_ids = missing_document_ids or []
        super().__init__(
            f"{len(missing_chunk_ids)} document chunk(s) missing during update."
        )


# Server-side error.type strings (not exposed as enums by opensearch-py; cf.
# _RETRYABLE_UPDATE_ERROR_TYPES above). Status codes use http.HTTPStatus.
_DOCUMENT_MISSING_ERROR_TYPE = "document_missing_exception"
_VERSION_CONFLICT_ERROR_TYPE = "version_conflict_engine_exception"
# Raised by a search whose PIT has expired/been deleted; we re-open and retry.
_SEARCH_CONTEXT_MISSING_ERROR_TYPE = "search_context_missing"
# Rejection by an index/cluster block, e.g. the read_only_allow_delete block
# OpenSearch applies when disk usage crosses the flood-stage watermark.
_CLUSTER_BLOCK_ERROR_TYPE = "cluster_block_exception"
# Rejection of a new index while the cluster setting cluster.blocks.create_index is on.
_INDEX_CREATION_BLOCK_ERROR_TYPE = "index_create_block_exception"
# Rejections of a query whose analyzed text exceeds indices.query.bool.max_clause_count.
# The type appears only in a nested cause, under HTTP 400 or 500.
_CLAUSE_LIMIT_ERROR_TYPES = frozenset({"too_many_clauses", "too_many_nested_clauses"})
# Chunks per PIT-scan page. A port doc-batch is small (INDEX_BATCH_SIZE docs), so
# one page covers a batch; paging still protects against a pathological doc.
_PIT_SCAN_PAGE_SIZE = 1000
# A scan that returns content vectors carries ~20 KB of JSON per chunk at 1024
# dimensions, so it reads smaller pages to bound worker memory.
_PIT_SCAN_PAGE_SIZE_WITH_VECTORS = 200
# Ids per mget request, so the body stays under the cluster's http.max_content_length.
_MGET_BATCH_SIZE = 500
# Primary shard count per index name. The count is fixed when an index is
# created, so it is read once per process. Creating or deleting the index in
# this process clears its entry; another process that recreates the index under
# the same name leaves a stale entry here until restart, which only chooses the
# slower hybrid search path, never wrong results.
_NUMBER_OF_SHARDS_BY_INDEX: dict[str, int] = {}


def is_cluster_block_error(e: Exception) -> bool:
    """True when a request was rejected by an index/cluster block rather than a
    problem with the request itself."""
    return isinstance(e, TransportError) and _CLUSTER_BLOCK_ERROR_TYPE in str(e.error)


def _contains_error_type(body: object, error_types: frozenset[str]) -> bool:
    if isinstance(body, dict):
        return body.get("type") in error_types or any(
            _contains_error_type(value, error_types) for value in body.values()
        )
    if isinstance(body, list):
        return any(_contains_error_type(item, error_types) for item in body)
    return False


def is_clause_limit_error(e: BaseException) -> bool:
    """True when a search was rejected because its query has more clauses than
    the cluster allows."""
    # TransportError.info reads args[2], which a hand-built error may lack.
    return (
        isinstance(e, TransportError)
        and len(e.args) > 2
        and _contains_error_type(e.info, _CLAUSE_LIMIT_ERROR_TYPES)
    )


class OpenSearchIndexWriteBlockedError(Exception):
    """An existing index rejected a write because of a block (e.g.
    read_only_allow_delete at the disk flood-stage watermark, or the write block
    a managed service applies under storage or heap pressure). The index is
    still fully readable — callers that can serve degraded may catch this.
    Never raised for a missing index or a blocked index creation."""


class OpenSearchIndexCreationBlockedError(Exception):
    """The cluster accepts no new index. Its answer does not give the reason."""

    def __init__(self, index_name: str) -> None:
        super().__init__(
            f"OpenSearch does not accept the new index {index_name}. The usual cause "
            "is a full disk: by default, OpenSearch blocks new indexes when the disk of "
            "each node is more than 90% full. Free disk space or use a larger disk. A "
            "managed service can also do this when its memory is short. If the block "
            "stays, check the cluster setting cluster.blocks.create_index."
        )


class SummarizedBulkIndexError(BulkIndexError):
    """BulkIndexError whose message is the per-item summary. The base class
    prints every item error, and their reasons can echo document content."""

    def __str__(self) -> str:
        return str(self.args[0])


class OpenSearchServerSideTimeout(Exception):
    """
    A server-side timeout occurred when searching an OpenSearch index.
    """


# A search that ran out of time on the server, or that the client stopped
# waiting for.
SEARCH_TIMEOUT_ERRORS: tuple[type[Exception], ...] = (
    OpenSearchServerSideTimeout,
    ConnectionTimeout,
)


def _summarize_write_errors(errors: list[dict[str, Any]]) -> str:
    """Reduce raw per-item write errors to (op, status, type) counts.

    Accepts bulk item errors ({op: {"status", "error"}}) and by-query failures
    ({"id", "status", "cause"}). A reason can echo the offending document's
    field values, so only op/status/type are surfaced — except a cluster
    block's reason, which the server builds from the index name and the block.
    """
    counts: Counter[tuple[str, Any, str]] = Counter()
    block_reason = ""
    for error in errors:
        if "cause" in error:
            op, status, err_obj = "by_query", error.get("status", 0), error["cause"]
        else:
            op, item = next(iter(error.items()), ("", {}))
            item = item if isinstance(item, dict) else {}
            status, err_obj = item.get("status", 0), item.get("error")
        err_obj = err_obj if isinstance(err_obj, dict) else {}
        err_type = err_obj.get("type", "")
        if err_type == _CLUSTER_BLOCK_ERROR_TYPE and not block_reason:
            block_reason = str(err_obj.get("reason", ""))
        counts[(op, status, err_type)] += 1
    summary = ", ".join(
        f"{count}x op={op or 'unknown'} status={status} type={err_type or 'unknown'}"
        for (op, status, err_type), count in sorted(
            counts.items(), key=lambda kv: str(kv)
        )
    )
    return f"{summary} ({block_reason})" if block_reason else summary


def _raise_summarized_by_query_error(e: TransportError, index_name: str) -> NoReturn:
    """Re-raise a rejected by-query request with a compact message.

    When every item fails, OpenSearch answers a by-query request with an error
    status whose body lists each failed chunk, and the client puts that whole
    body into the exception text (thousands of entries per document).
    """
    info = e.info if isinstance(e.info, dict) else {}
    failures = info.get("failures")
    if not isinstance(failures, list):
        raise e
    message = (
        f"By-query write to index {index_name} was rejected (status "
        f"{e.status_code}, total={info.get('total')}, "
        f"deleted={info.get('deleted')}, updated={info.get('updated')}): "
        f"{_summarize_write_errors(failures)}"
    )
    # from None: the cause's text is the full per-chunk body this replaces.
    if is_cluster_block_error(e):
        raise OpenSearchIndexWriteBlockedError(message) from None
    raise RuntimeError(message) from None


def get_new_body_without_vectors(body: dict[str, Any]) -> dict[str, Any]:
    """Recursively replaces vectors in the body with their length.

    TODO(andrei): Do better.

    Args:
        body: The body to replace the vectors.

    Returns:
        A copy of body with vectors replaced with their length.
    """
    new_body: dict[str, Any] = {}
    for k, v in body.items():
        if k == "vector":
            new_body[k] = len(v)
        elif isinstance(v, dict):
            new_body[k] = get_new_body_without_vectors(v)
        elif isinstance(v, list) and len(v) > 0 and isinstance(v[0], dict):
            new_body[k] = [get_new_body_without_vectors(item) for item in v]
        else:
            new_body[k] = v
    return new_body


class OpenSearchClient(AbstractContextManager):
    """Client for interacting with OpenSearch for cluster-level operations.

    Args:
        host: The host of the OpenSearch cluster.
        port: The port of the OpenSearch cluster.
        auth: The basic-auth credentials for the OpenSearch cluster, a tuple of
            (username, password). Used only when auth_method is BASIC; ignored
            for IAM.
        use_ssl: Whether to use SSL for the OpenSearch cluster. Defaults to
            True.
        verify_certs: Whether to verify the server certificate. Defaults to
            OPENSEARCH_VERIFY_CERTS.
        ca_certs: CA bundle path used to verify the server certificate.
        client_cert: Client certificate path for mutual TLS.
        client_key: Client private key path for mutual TLS.
        ssl_show_warn: Whether to show warnings for SSL certificates. Defaults
            to False.
        timeout: The timeout for the OpenSearch cluster. Defaults to
            DEFAULT_OPENSEARCH_CLIENT_TIMEOUT_S.
        auth_method: Whether to authenticate with HTTP basic auth or AWS SigV4
            (IAM). Defaults to OPENSEARCH_AUTH_METHOD.
        aws_region: AWS region used for SigV4 signing. Required when auth_method
            is IAM. Defaults to OPENSEARCH_AWS_REGION.
        max_retries: Maximum transport retries after a failed request.
        aws_service: AWS service name for SigV4 signing ("es" for managed
            domains, "aoss" for Serverless). Defaults to OPENSEARCH_AWS_SERVICE.
    """

    def __init__(
        self,
        host: str = OPENSEARCH_HOST,
        port: int = OPENSEARCH_REST_API_PORT,
        auth: tuple[str, str] = (OPENSEARCH_ADMIN_USERNAME, OPENSEARCH_ADMIN_PASSWORD),
        use_ssl: bool = OPENSEARCH_USE_SSL,
        verify_certs: bool = OPENSEARCH_VERIFY_CERTS,
        ca_certs: str | None = OPENSEARCH_CA_CERTS,
        client_cert: str | None = OPENSEARCH_CLIENT_CERT,
        client_key: str | None = OPENSEARCH_CLIENT_KEY,
        ssl_show_warn: bool = False,
        timeout: int = DEFAULT_OPENSEARCH_CLIENT_TIMEOUT_S,
        auth_method: OpenSearchAuthMethod = OPENSEARCH_AUTH_METHOD,
        aws_region: str | None = OPENSEARCH_AWS_REGION,
        aws_service: str = OPENSEARCH_AWS_SERVICE,
        max_retries: int = 3,
    ):
        logger.debug(
            "Creating OpenSearch client with host %s, port %s, auth method "
            "%s and timeout %s seconds.",
            host,
            port,
            auth_method.value,
            timeout,
        )
        http_auth: tuple[str, str] | Urllib3AWSV4SignerAuth
        if auth_method == OpenSearchAuthMethod.IAM:
            if not aws_region:
                raise ValueError(
                    "aws_region is required for IAM authentication to OpenSearch."
                )
            # SigV4 signing for an AWS managed domain whose FGAC master is an
            # IAM ARN. Credentials come from the default boto3 chain (env, IRSA,
            # instance/task role); the signer refreshes them per request.
            import boto3

            credentials = boto3.Session().get_credentials()
            if credentials is None:
                raise ValueError(
                    "OpenSearch IAM authentication is enabled but no AWS credentials "
                    "could be resolved from the environment."
                )
            http_auth = Urllib3AWSV4SignerAuth(credentials, aws_region, aws_service)
        else:
            http_auth = auth
        self._client = OpenSearch(
            hosts=[{"host": host, "port": port}],
            http_auth=http_auth,
            use_ssl=use_ssl,
            verify_certs=verify_certs,
            ca_certs=ca_certs,
            client_cert=client_cert,
            client_key=client_key,
            ssl_show_warn=ssl_show_warn,
            # NOTE: This timeout applies to all requests the client makes,
            # including bulk indexing. When exceeded, the client will raise a
            # ConnectionTimeout and return no useful results. The OpenSearch
            # server will log that the client cancelled the request. To get
            # partial results from OpenSearch, pass in a timeout parameter to
            # your request body that is less than this value.
            timeout=timeout,
            max_retries=max_retries,
        )

    def get_node_resource_stats(self) -> NodesResourceStats:
        response: dict[str, Any] = self._client.nodes.stats(
            node_id="data:true",
            metric="jvm,fs",
            params={
                "request_timeout": RESOURCE_CHECK_TIMEOUT_SECONDS,
                "timeout": f"{RESOURCE_CHECK_TIMEOUT_SECONDS}s",
                "filter_path": "_nodes.failed,nodes.*.jvm.mem.heap_used_percent,nodes.*.fs.data.total_in_bytes,nodes.*.fs.data.available_in_bytes",
            },
        )
        return NodesResourceStats.model_validate(response)

    def get_vector_resource_stats(self) -> VectorResourceStats:
        """Estimates each data node's vector memory use against its file cache.

        Lucene reads vectors through the OS file cache, so k-NN native graph
        memory stays 0 for Onyx indexes and cannot show the pressure.
        """
        memory: NodesMemoryStats = self.get_node_memory_stats()
        vectors: dict[str, NodeVectorBytes] = self.get_node_vector_bytes()
        breaker: dict[str, Any] = self._client.transport.perform_request(
            "GET",
            "/_plugins/_knn/stats/circuit_breaker_triggered",
            params={
                "request_timeout": RESOURCE_CHECK_TIMEOUT_SECONDS,
                "timeout": f"{RESOURCE_CHECK_TIMEOUT_SECONDS}s",
            },
        )
        return VectorResourceStats.model_validate(
            {
                # A node that did not answer fails the check, as k-NN stats did.
                "_nodes": {"failed": memory.failed},
                "circuit_breaker_triggered": bool(
                    breaker.get("circuit_breaker_triggered")
                ),
                "nodes": {
                    node_id: VectorNodeStats(
                        usage_percent=vector_usage_percent(
                            vectors.get(node_id, NodeVectorBytes()).vector_bytes,
                            node.file_cache_bytes,
                        )
                    )
                    for node_id, node in memory.nodes.items()
                },
            }
        )

    def get_node_memory_stats(self) -> NodesMemoryStats:
        """Returns memory, disk, CPU and search queue stats per data node."""
        response: dict[str, Any] = self._client.nodes.stats(
            node_id="data:true",
            metric="os,jvm,fs,thread_pool",
            params={
                "request_timeout": RESOURCE_CHECK_TIMEOUT_SECONDS,
                "timeout": f"{RESOURCE_CHECK_TIMEOUT_SECONDS}s",
                "filter_path": ",".join(
                    ["_nodes.failed"]
                    + [
                        f"nodes.*.{path}"
                        for path in (
                            "name",
                            "os.mem.total_in_bytes",
                            "os.cgroup.memory.limit_in_bytes",
                            "os.cpu.percent",
                            "os.cpu.load_average.1m",
                            "jvm.mem.heap_used_in_bytes",
                            "jvm.mem.heap_max_in_bytes",
                            "fs.total.total_in_bytes",
                            "fs.total.available_in_bytes",
                            "thread_pool.search.queue",
                            "thread_pool.search.rejected",
                        )
                    ]
                ),
            },
        )
        stats: dict[str, NodeMemoryStats] = {}
        for node_id, node in response.get("nodes", {}).items():
            os_stats: dict[str, Any] = node.get("os", {})
            memory_bytes: int = os_stats["mem"]["total_in_bytes"]
            # The cgroup limit is a string: "max", or a huge number when unset.
            limit: str = str(
                os_stats.get("cgroup", {}).get("memory", {}).get("limit_in_bytes", "")
            )
            if limit.isdigit() and 0 < int(limit) < memory_bytes:
                memory_bytes = int(limit)
            cpu: dict[str, Any] = os_stats.get("cpu", {})
            search_pool: dict[str, Any] = node.get("thread_pool", {}).get("search", {})
            stats[node_id] = NodeMemoryStats(
                name=node.get("name", node_id),
                memory_bytes=memory_bytes,
                heap_max_bytes=node["jvm"]["mem"]["heap_max_in_bytes"],
                heap_used_bytes=node["jvm"]["mem"]["heap_used_in_bytes"],
                disk_total_bytes=node["fs"]["total"]["total_in_bytes"],
                disk_available_bytes=node["fs"]["total"]["available_in_bytes"],
                cpu_percent=cpu.get("percent", 0),
                load_average_1m=cpu.get("load_average", {}).get("1m"),
                search_queue=search_pool.get("queue", 0),
                search_rejected=search_pool.get("rejected", 0),
            )
        return NodesMemoryStats(
            failed=response.get("_nodes", {}).get("failed", 0), nodes=stats
        )

    def get_node_vector_bytes(
        self, index_name: str | None = None
    ) -> dict[str, NodeVectorBytes]:
        """Sums the vector files that search reads per node, over all shards.

        index_name limits the sum to one index; None counts every index.

        A shard copy needs its HNSW graph (vex) and the vectors the graph walk
        compares: the quantized copy (veq, veb) when the field is quantized,
        else the float32 vectors (vec). A quantized field keeps its float32
        copy on disk for rescoring a few results, which reads little of it.
        """
        response: dict[str, Any] = self._client.indices.stats(
            index=None if index_name is None else OPENSEARCH_INDEX_PREFIX + index_name,
            metric="segments",
            params={
                "level": "shards",
                "include_segment_file_sizes": "true",
                "request_timeout": RESOURCE_CHECK_TIMEOUT_SECONDS,
                "filter_path": ",".join(
                    ["_shards.failed", "indices.*.shards.*.routing.node"]
                    + [
                        f"indices.*.shards.*.segments.file_sizes.{ext}.size_in_bytes"
                        for ext in _VECTOR_FILE_EXTENSIONS
                    ]
                ),
            },
        )
        failed: int = response.get("_shards", {}).get("failed", 0)
        if failed:
            # Partial totals would understate the vectors; fail like a timeout.
            raise RuntimeError(f"{failed} shard copies did not return their stats")
        per_node: dict[str, NodeVectorBytes] = {}
        for index in response.get("indices", {}).values():
            for copies in index.get("shards", {}).values():
                for copy in copies:
                    node_id: str | None = copy.get("routing", {}).get("node")
                    if node_id is None:
                        continue
                    sizes: dict[str, Any] = copy.get("segments", {}).get(
                        "file_sizes", {}
                    )
                    quantized: int = _file_size(sizes, "veq") + _file_size(sizes, "veb")
                    node: NodeVectorBytes = per_node.setdefault(
                        node_id, NodeVectorBytes()
                    )
                    node.vector_bytes += _file_size(sizes, "vex") + (
                        quantized or _file_size(sizes, "vec")
                    )
                    node.shard_count += 1
        return per_node

    def get_index_summaries(self, index_names: list[str]) -> dict[str, dict[str, str]]:
        """Returns the _cat/indices row of each named index that exists."""
        rows: list[dict[str, str]] = self._client.cat.indices(
            format="json",
            params={
                "bytes": "b",
                "h": "index,health,pri,rep,docs.count,docs.deleted,store.size",
                "request_timeout": RESOURCE_CHECK_TIMEOUT_SECONDS,
            },
        )
        wanted: dict[str, str] = {
            OPENSEARCH_INDEX_PREFIX + name: name for name in index_names
        }
        return {wanted[row["index"]]: row for row in rows if row.get("index") in wanted}

    def __exit__(self, *_: Any) -> None:
        self.close()

    def __del__(self) -> None:
        try:
            self.close()
        except Exception:
            pass

    @log_function_time(debug_only=True, include_args=True)
    def create_search_pipeline(
        self,
        pipeline_id: str,
        pipeline_body: dict[str, Any],
    ) -> None:
        """Creates a search pipeline.

        See the OpenSearch documentation for more information on the search
        pipeline body.
        https://docs.opensearch.org/latest/search-plugins/search-pipelines/index/

        Args:
            pipeline_id: The ID of the search pipeline to create.
            pipeline_body: The body of the search pipeline to create.

        Raises:
            Exception: There was an error creating the search pipeline.
        """
        response = self._client.search_pipeline.put(
            id=OPENSEARCH_INDEX_PREFIX + pipeline_id, body=pipeline_body
        )
        if not response.get("acknowledged", False):
            raise RuntimeError(f"Failed to create search pipeline {pipeline_id}.")

    @log_function_time(debug_only=True, include_args=True)
    def delete_search_pipeline(self, pipeline_id: str) -> None:
        """Deletes a search pipeline.

        Args:
            pipeline_id: The ID of the search pipeline to delete.

        Raises:
            Exception: There was an error deleting the search pipeline.
        """
        response = self._client.search_pipeline.delete(
            id=OPENSEARCH_INDEX_PREFIX + pipeline_id
        )
        if not response.get("acknowledged", False):
            raise RuntimeError(f"Failed to delete search pipeline {pipeline_id}.")

    @log_function_time(debug_only=True, include_args=True)
    def put_cluster_settings(self, settings: dict[str, Any]) -> bool:
        """Puts cluster settings.

        Args:
            settings: The settings to put.

        Raises:
            Exception: There was an error putting the cluster settings.

        Returns:
            True if the settings were put successfully, False otherwise.
        """
        response = self._client.cluster.put_settings(body=settings)
        if response.get("acknowledged", False):
            logger.info("Successfully put cluster settings.")
            return True
        else:
            logger.error("Failed to put cluster settings: %s.", response)
            return False

    @log_function_time(debug_only=True)
    def list_index_names(self, pattern: str) -> list[str]:
        """Names of the indices matching a wildcard pattern, sorted. A pattern
        that matches nothing gives an empty list."""
        response = self._client.cat.indices(
            index=OPENSEARCH_INDEX_PREFIX + pattern, format="json", h="index"
        )
        return sorted(
            row["index"].removeprefix(OPENSEARCH_INDEX_PREFIX) for row in response
        )

    @log_function_time(debug_only=True)
    def list_indices_with_info(self) -> list[IndexInfo]:
        """
        Lists the indices in the OpenSearch cluster with information about each
        index. With OPENSEARCH_INDEX_PREFIX, it lists only the indices of this
        prefix, by their names without it.

        Returns:
            A list of IndexInfo objects for each index.
        """
        response = self._client.cat.indices(
            index=OPENSEARCH_INDEX_PREFIX + "*" if OPENSEARCH_INDEX_PREFIX else None,
            format="json",
        )
        indices: list[IndexInfo] = [
            IndexInfo(
                name=raw_index_info.get("index", "").removeprefix(
                    OPENSEARCH_INDEX_PREFIX
                ),
                health=raw_index_info.get("health", ""),
                status=raw_index_info.get("status", ""),
                num_primary_shards=raw_index_info.get("pri", ""),
                num_replica_shards=raw_index_info.get("rep", ""),
                docs_count=raw_index_info.get("docs.count", ""),
                docs_deleted=raw_index_info.get("docs.deleted", ""),
                created_at=raw_index_info.get("creation.date.string", ""),
                total_size=raw_index_info.get("store.size", ""),
                primary_shards_size=raw_index_info.get("pri.store.size", ""),
            )
            for raw_index_info in response
        ]
        return indices

    @log_function_time(debug_only=True, include_args=True)
    def cluster_health(
        self,
        level: str = "cluster",
        index: str | None = None,
    ) -> dict[str, Any]:
        """Gets the cluster health.

        See the OpenSearch documentation for more information on the cluster
        health API:
        https://docs.opensearch.org/latest/api-reference/cluster-api/cluster-health/

        Args:
            level: The level of detail. One of "cluster", "indices", "shards",
                or "awareness_attributes". Defaults to "cluster".
            index: Optionally scope the health response to a specific index.
                Defaults to None (whole cluster).

        Returns:
            The raw cluster health response.
        """
        return self._client.cluster.health(
            index=None if index is None else OPENSEARCH_INDEX_PREFIX + index,
            level=level,
        )

    @log_function_time(debug_only=True, include_args=True)
    def cat_shards(
        self,
        index: str | None = None,
        columns: str = "index,shard,prirep,state,unassigned.reason,unassigned.for,node",
    ) -> list[dict[str, Any]]:
        """Lists shards in the cluster.

        See the OpenSearch documentation for more information on the cat shards
        API:
        https://docs.opensearch.org/latest/api-reference/cat/cat-shards/

        Args:
            index: Optionally scope to a specific index, by its name in the
                cluster with any OPENSEARCH_INDEX_PREFIX. Defaults to None (all
                indices).
            columns: Comma-separated list of columns to return. Maps to the
                ``h`` query parameter.

        Returns:
            A list of dicts, one per shard, with the requested columns as keys.
        """
        return self._client.cat.shards(format="json", h=columns, index=index)

    @log_function_time(debug_only=True, include_args=True)
    def allocation_explain(
        self,
        index: str | None = None,
        shard: int | None = None,
        primary: bool | None = None,
    ) -> dict[str, Any]:
        """Explains why a shard is or is not allocated.

        With no args, OpenSearch picks an arbitrary unassigned shard to explain.
        To scope to a specific shard, all three args must be provided together.

        See the OpenSearch documentation for more information on the cluster
        allocation explain API:
        https://docs.opensearch.org/latest/api-reference/cluster-api/cluster-allocation/

        Args:
            index: The index name.
            shard: The shard ID.
            primary: Whether the shard is a primary (True) or replica (False).

        Returns:
            The raw allocation explanation response.
        """
        body: dict[str, Any] = {}
        if index is not None:
            body["index"] = index
        if shard is not None:
            body["shard"] = shard
        if primary is not None:
            body["primary"] = primary
        return self._client.cluster.allocation_explain(body=body or None)

    @log_function_time(debug_only=True)
    def reroute_retry_failed(self) -> dict[str, Any]:
        """Triggers a cluster reroute with retry_failed=true.

        Useful when shards are stuck UNASSIGNED due to ALLOCATION_FAILED with
        max retries exceeded (default 5). This resets the failure counter and
        attempts allocation again. The cluster's own allocation_explain output
        recommends this when the ``max_retry`` decider is blocking.

        See the OpenSearch documentation for more information on the cluster
        reroute API:
        https://docs.opensearch.org/latest/api-reference/cluster-api/cluster-reroute/

        Returns:
            The raw reroute response. Includes ``acknowledged`` and the
                post-reroute cluster state.
        """
        return self._client.cluster.reroute(retry_failed=True)

    @log_function_time(debug_only=True)
    def ping(self) -> bool:
        """Pings the OpenSearch cluster.

        Returns:
            True if OpenSearch could be reached, False if it could not.
        """
        # opensearch-py's ping() discards the error, which hides TLS and auth
        # failures from the readiness probe logs.
        try:
            return bool(self._client.transport.perform_request("HEAD", "/"))
        except TransportError as e:
            logger.warning("[OpenSearch] Ping failed: %s", e)
            return False

    @log_function_time(debug_only=True)
    def get_opensearch_version(self) -> tuple[int, int] | None:
        """Returns the (major, minor) OpenSearch version of the cluster.

        An AWS domain in Elasticsearch compatibility mode
        (override_main_response_version) reports Elasticsearch 7.10.2 on its
        main endpoint, so its version is read from the nodes instead: the
        oldest node's, which limits what the cluster can index.

        Returns:
            None if the cluster does not report an OpenSearch version, or if a
            node did not answer, since the oldest version is then unknown.
        """
        version_info: dict[str, Any] = self._client.info()["version"]
        if version_info.get("distribution") == "opensearch":
            return _major_minor(version_info["number"])
        if version_info.get("number") != ELASTICSEARCH_COMPATIBILITY_VERSION:
            return None
        response: dict[str, Any] = self._client.nodes.info(
            params={"filter_path": "_nodes.failed,nodes.*.version"}
        )
        if response.get("_nodes", {}).get("failed", 0):
            return None
        numbers: list[str] = [
            node["version"]
            for node in response.get("nodes", {}).values()
            if node.get("version")
        ]
        # Nodes of a real Elasticsearch 7.10.2 cluster report 7.10.2 too;
        # OpenSearch nodes report their own version.
        if not numbers or ELASTICSEARCH_COMPATIBILITY_VERSION in numbers:
            return None
        return min(_major_minor(number) for number in numbers)

    def close(self) -> None:
        """Closes the client.

        Raises:
            Exception: There was an error closing the client.
        """
        self._client.close()


class OpenSearchIndexClient(OpenSearchClient):
    """Client for interacting with OpenSearch for index-level operations.

    OpenSearch's Python module has pretty bad typing support so this client
    attempts to protect the rest of the codebase from this. As a consequence,
    most methods here return the minimum data needed for the rest of Onyx, and
    tend to rely on Exceptions to handle errors.

    TODO(andrei): This class currently assumes the structure of the database
    schema when it returns a DocumentChunk. Make the class, or at least the
    search method, templated on the structure the caller can expect.

    Args:
        index_name: The name of the index to interact with. In the cluster,
            OPENSEARCH_INDEX_PREFIX starts this name.
        host: The host of the OpenSearch cluster.
        port: The port of the OpenSearch cluster.
        auth: The basic-auth credentials for the OpenSearch cluster, a tuple of
            (username, password). Used only when auth_method is BASIC; ignored
            for IAM.
        use_ssl: Whether to use SSL for the OpenSearch cluster. Defaults to
            True.
        verify_certs: Whether to verify the server certificate. Defaults to
            OPENSEARCH_VERIFY_CERTS.
        ca_certs: CA bundle path used to verify the server certificate.
        client_cert: Client certificate path for mutual TLS.
        client_key: Client private key path for mutual TLS.
        ssl_show_warn: Whether to show warnings for SSL certificates. Defaults
            to False.
        timeout: The timeout for the OpenSearch cluster. Defaults to
            DEFAULT_OPENSEARCH_CLIENT_TIMEOUT_S.
        auth_method: Whether to authenticate with HTTP basic auth or AWS SigV4
            (IAM). Defaults to OPENSEARCH_AUTH_METHOD.
        aws_region: AWS region used for SigV4 signing. Required when auth_method
            is IAM. Defaults to OPENSEARCH_AWS_REGION.
        aws_service: AWS service name for SigV4 signing ("es" for managed
            domains, "aoss" for Serverless). Defaults to OPENSEARCH_AWS_SERVICE.
    """

    def __init__(
        self,
        index_name: str,
        host: str = OPENSEARCH_HOST,
        port: int = OPENSEARCH_REST_API_PORT,
        auth: tuple[str, str] = (OPENSEARCH_ADMIN_USERNAME, OPENSEARCH_ADMIN_PASSWORD),
        use_ssl: bool = OPENSEARCH_USE_SSL,
        verify_certs: bool = OPENSEARCH_VERIFY_CERTS,
        ca_certs: str | None = OPENSEARCH_CA_CERTS,
        client_cert: str | None = OPENSEARCH_CLIENT_CERT,
        client_key: str | None = OPENSEARCH_CLIENT_KEY,
        ssl_show_warn: bool = False,
        timeout: int = DEFAULT_OPENSEARCH_CLIENT_TIMEOUT_S,
        emit_metrics: bool = True,
        auth_method: OpenSearchAuthMethod = OPENSEARCH_AUTH_METHOD,
        aws_region: str | None = OPENSEARCH_AWS_REGION,
        aws_service: str = OPENSEARCH_AWS_SERVICE,
    ):
        super().__init__(
            host=host,
            port=port,
            auth=auth,
            use_ssl=use_ssl,
            verify_certs=verify_certs,
            ca_certs=ca_certs,
            client_cert=client_cert,
            client_key=client_key,
            ssl_show_warn=ssl_show_warn,
            timeout=timeout,
            auth_method=auth_method,
            aws_region=aws_region,
            aws_service=aws_service,
        )
        self._index_name = OPENSEARCH_INDEX_PREFIX + index_name
        self._emit_metrics = emit_metrics
        logger.debug(
            "OpenSearch client created successfully for index %s.",
            self._index_name,
        )

    @log_function_time(debug_only=True, include_args=True)
    def create_index(self, mappings: dict[str, Any], settings: dict[str, Any]) -> None:
        """Creates the index.

        See the OpenSearch documentation for more information on mappings and
        settings.

        Args:
            mappings: The mappings for the index to create.
            settings: The settings for the index to create.

        Raises:
            OpenSearchIndexCreationBlockedError: The cluster accepts no new index.
            Exception: There was an error creating the index.
        """
        body: dict[str, Any] = {
            "mappings": mappings,
            "settings": settings,
        }
        logger.debug("Creating index %s.", self._index_name)
        _NUMBER_OF_SHARDS_BY_INDEX.pop(self._index_name, None)
        try:
            response = self._client.indices.create(index=self._index_name, body=body)
        except TransportError as e:
            if e.error == _INDEX_CREATION_BLOCK_ERROR_TYPE:
                raise OpenSearchIndexCreationBlockedError(self._index_name) from e
            raise
        if not response.get("acknowledged", False):
            raise RuntimeError(f"Failed to create index {self._index_name}.")
        response_index = response.get("index", "")
        if response_index != self._index_name:
            raise RuntimeError(
                f"OpenSearch responded with index name {response_index} when creating index "
                f"{self._index_name}."
            )
        logger.debug("Index %s created successfully.", self._index_name)

    @log_function_time(debug_only=True)
    def delete_index(self) -> bool:
        """Deletes the index.

        Raises:
            Exception: There was an error deleting the index.

        Returns:
            True if the index was deleted, False if it did not exist.
        """
        if not self._client.indices.exists(index=self._index_name):
            logger.warning(
                "Tried to delete index %s but it does not exist.",
                self._index_name,
            )
            return False

        logger.info("Deleting index %s.", self._index_name)
        _NUMBER_OF_SHARDS_BY_INDEX.pop(self._index_name, None)
        response = self._client.indices.delete(index=self._index_name)
        if not response.get("acknowledged", False):
            raise RuntimeError(f"Failed to delete index {self._index_name}.")
        logger.info("Index %s deleted successfully.", self._index_name)
        return True

    @log_function_time(debug_only=True)
    def index_exists(self) -> bool:
        """Checks if the index exists.

        Raises:
            Exception: There was an error checking if the index exists.

        Returns:
            True if the index exists, False if it does not.
        """
        return self._client.indices.exists(index=self._index_name)

    @log_function_time(debug_only=True, include_args=True)
    def put_mapping(self, mappings: dict[str, Any]) -> None:
        """Updates the index mapping in an idempotent manner.

        - Existing fields with the same definition: No-op (succeeds silently).
        - New fields: Added to the index.
        - Existing fields with different types: Raises exception (requires
          reindex).

        See the OpenSearch documentation for more information:
        https://docs.opensearch.org/latest/api-reference/index-apis/put-mapping/

        Args:
            mappings: The complete mapping definition to apply. This will be
                merged with existing mappings in the index.

        Raises:
            Exception: There was an error updating the mappings, such as
                attempting to change the type of an existing field.
        """
        logger.debug("Putting mappings for index %s.", self._index_name)
        response = self._client.indices.put_mapping(
            index=self._index_name, body=mappings
        )
        if not response.get("acknowledged", False):
            raise RuntimeError(
                f"Failed to put the mapping update for index {self._index_name}."
            )
        logger.debug("Successfully put mappings for index %s.", self._index_name)

    def get_field_mapping(self, field_name: str) -> dict[str, Any] | None:
        """Returns the index's mapping of a top-level field, or None when the
        field is not mapped."""
        mappings: dict[str, Any] = self._client.indices.get_mapping(
            index=self._index_name
        )
        properties: dict[str, Any] = (
            mappings.get(self._index_name, {}).get("mappings", {}).get("properties", {})
        )
        return properties.get(field_name)

    def get_vector_field_encoder(self, field_name: str) -> dict[str, Any] | None:
        """Returns the encoder of a knn_vector field's HNSW method.

        Returns None when the field is not mapped or has no encoder.
        """
        field: dict[str, Any] | None = self.get_field_mapping(field_name)
        if field is None:
            return None
        encoder: dict[str, Any] | None = (
            field.get("method", {}).get("parameters", {}).get("encoder")
        )
        return encoder

    @log_function_time(debug_only=True, include_args=True)
    def validate_index(self, expected_mappings: dict[str, Any]) -> bool:
        """Validates the index.

        Short-circuit returns False on the first mismatch. Logs the mismatch.

        See the OpenSearch documentation for more information on the index
        mappings.
        https://docs.opensearch.org/latest/mappings/

        Args:
            mappings: The expected mappings of the index to validate.

        Raises:
            Exception: There was an error validating the index.

        Returns:
            True if the index is valid, False if it is not based on the mappings
                supplied.
        """
        # OpenSearch's documentation makes no mention of what happens when you
        # invoke client.indices.get on an index that does not exist, so we check
        # for existence explicitly just to be sure.
        exists_response = self.index_exists()
        if not exists_response:
            logger.warning(
                "Tried to validate index %s but it does not exist.",
                self._index_name,
            )
            return False
        logger.debug("Validating index %s.", self._index_name)

        get_result = self._client.indices.get(index=self._index_name)
        index_info: dict[str, Any] = get_result.get(self._index_name, {})
        if not index_info:
            raise ValueError(
                f"Bug: OpenSearch did not return any index info for index {self._index_name}, "
                "even though it confirmed that the index exists."
            )
        index_mapping_properties: dict[str, Any] = index_info.get("mappings", {}).get(
            "properties", {}
        )
        expected_mapping_properties: dict[str, Any] = expected_mappings.get(
            "properties", {}
        )
        if not expected_mapping_properties:
            raise RuntimeError(
                "Bug: No properties were found in the provided expected mappings."
            )

        for property in expected_mapping_properties:
            if property not in index_mapping_properties:
                logger.warning(
                    'The field "%s" was not found in the index %s.',
                    property,
                    self._index_name,
                )
                return False

            expected_property_type = expected_mapping_properties[property].get(
                "type", ""
            )
            if not expected_property_type:
                raise RuntimeError(
                    f'Bug: The field "{property}" in the supplied expected schema mappings has no type.'
                )

            index_property_type = index_mapping_properties[property].get("type", "")
            if expected_property_type != index_property_type:
                logger.warning(
                    'The field "%s" in the index %s has type %s '
                    "but the expected type is %s.",
                    property,
                    self._index_name,
                    index_property_type,
                    expected_property_type,
                )
                return False

        logger.debug("Index %s validated successfully.", self._index_name)
        return True

    @log_function_time(debug_only=True, include_args=True)
    def update_settings(
        self,
        settings: dict[str, Any],
        timeout: float = DEFAULT_INDEX_SETTINGS_TIMEOUT_S,
    ) -> None:
        """Updates the settings of the index.

        See the OpenSearch documentation for more information on the index
        settings.
        https://docs.opensearch.org/latest/install-and-configure/configuring-opensearch/index-settings/

        Args:
            settings: The settings to update the index with.

        Raises:
            Exception: There was an error updating the settings of the index.
        """
        logger.debug("Updating settings of index %s.", self._index_name)
        params = {
            "timeout": timeout,
        }
        response = self._client.indices.put_settings(
            index=self._index_name, body=settings, params=params
        )
        if not response.get("acknowledged", False):
            raise RuntimeError(
                f"Failed to update settings of index {self._index_name}."
            )
        logger.debug("Settings of index %s updated successfully.", self._index_name)

    @log_function_time(debug_only=True)
    def get_settings(
        self,
        include_defaults: bool = False,
        flat_settings: bool = False,
        pretty: bool = False,
        human: bool = False,
        timeout: float = DEFAULT_INDEX_SETTINGS_TIMEOUT_S,
    ) -> tuple[dict[str, Any], dict[str, Any] | None]:
        """Gets the settings of the index.

        Args:
            include_defaults: Whether to include default settings which have not
                been explicitly set. Defaults to False.
            flat_settings: Whether to return settings in flat format vs nested
                dictionaries. Defaults to False.
            pretty: Whether to pretty-format the returned JSON response.
                Defaults to False.
            human: Whether to return statistics in human-readable format.
                Defaults to False.

        Returns:
            The settings of the index, and optionally the default settings. If
                include_defaults is False, the default settings will be None.

        Raises:
            Exception: There was an error getting the settings of the index.
        """
        logger.debug("Getting settings of index %s.", self._index_name)
        params = {
            "include_defaults": str(include_defaults).lower(),
            "flat_settings": str(flat_settings).lower(),
            "pretty": str(pretty).lower(),
            "human": str(human).lower(),
            "timeout": timeout,
        }
        response = self._client.indices.get_settings(
            index=self._index_name, params=params
        )
        return response[self._index_name]["settings"], response[self._index_name].get(
            "defaults", None
        )

    def get_number_of_shards(self) -> int:
        """Returns the number of primary shards of the index.

        Reads the index settings once per process for each index name.

        Raises:
            Exception: There was an error getting the settings of the index.
        """
        number_of_shards = _NUMBER_OF_SHARDS_BY_INDEX.get(self._index_name)
        if number_of_shards is None:
            settings, _ = self.get_settings()
            number_of_shards = int(settings["index"]["number_of_shards"])
            _NUMBER_OF_SHARDS_BY_INDEX[self._index_name] = number_of_shards
        return number_of_shards

    @log_function_time(debug_only=True)
    def open_index(self, timeout: float = DEFAULT_INDEX_SETTINGS_TIMEOUT_S) -> None:
        """Opens the index.

        Raises:
            Exception: There was an error opening the index.
        """
        logger.debug("Opening index %s.", self._index_name)
        params = {
            "timeout": timeout,
        }
        response = self._client.indices.open(index=self._index_name, params=params)
        if not response.get("acknowledged", False):
            raise RuntimeError(f"Failed to open index {self._index_name}.")
        logger.debug("Index %s opened successfully.", self._index_name)

    @log_function_time(debug_only=True)
    def close_index(self, timeout: float = DEFAULT_INDEX_SETTINGS_TIMEOUT_S) -> None:
        """Closes the index.

        Raises:
            Exception: There was an error closing the index.
        """
        logger.debug("Closing index %s.", self._index_name)
        params = {
            "timeout": timeout,
        }
        response = self._client.indices.close(index=self._index_name, params=params)
        if not response.get("acknowledged", False):
            raise RuntimeError(f"Failed to close index {self._index_name}.")
        logger.debug("Index %s closed successfully.", self._index_name)

    @log_function_time(
        debug_only=True,
        include_args_subset={
            "document": str,
            "tenant_state": str,
            "update_if_exists": str,
        },
    )
    def index_document(
        self,
        document: DocumentChunk,
        tenant_state: TenantState,
        update_if_exists: bool = False,
    ) -> None:
        """Indexes a document.

        Args:
            document: The document to index. In Onyx this is a chunk of a
                document, OpenSearch simply refers to this as a document as
                well.
            tenant_state: The tenant state of the caller.
            update_if_exists: Whether to update the document if it already
                exists. If False, will raise an exception if the document
                already exists. Defaults to False.

        Raises:
            Exception: There was an error indexing the document. This includes
                the case where a document with the same ID already exists if
                update_if_exists is False.
        """
        logger.debug(
            "Trying to index document ID %s for tenant %s. update_if_exists=%s.",
            document.document_id,
            tenant_state.tenant_id,
            update_if_exists,
        )
        document_chunk_id: str = get_opensearch_doc_chunk_id(
            tenant_state=tenant_state,
            document_id=document.document_id,
            chunk_index=document.chunk_index,
            max_chunk_size=document.max_chunk_size,
        )
        body: dict[str, Any] = document.model_dump(exclude_none=True)
        # client.create will raise if a doc with the same ID exists.
        # client.index does not do this.
        if update_if_exists:
            result = self._client.index(
                index=self._index_name, id=document_chunk_id, body=body
            )
        else:
            result = self._client.create(
                index=self._index_name, id=document_chunk_id, body=body
            )
        result_id = result.get("_id", "")
        # Sanity check.
        if result_id != document_chunk_id:
            raise RuntimeError(
                f'Upon trying to index a document, OpenSearch responded with ID "{result_id}" '
                f'instead of "{document_chunk_id}" which is the ID it was given.'
            )
        result_string: str = result.get("result", "")
        match result_string:
            # Sanity check.
            case "created":
                pass
            case "updated":
                if not update_if_exists:
                    raise RuntimeError(
                        f'The OpenSearch client returned result "updated" for indexing document '
                        f'chunk "{document_chunk_id}". This indicates that a document chunk with '
                        "that ID already exists, which is not expected."
                    )
            case _:
                raise RuntimeError(
                    f'Unknown OpenSearch indexing result: "{result_string}".'
                )
        logger.debug("Successfully indexed %s.", document_chunk_id)

    @log_function_time(
        debug_only=True,
        include_args_subset={
            "documents": len,
            "tenant_state": str,
            "update_if_exists": str,
            "use_create_only": str,
        },
    )
    def bulk_index_documents(
        self,
        documents: list[DocumentChunk],
        tenant_state: TenantState,
        update_if_exists: bool = False,
        use_create_only: bool = False,
    ) -> None:
        """Bulk indexes documents.

        Raises if there are any errors during the bulk index. It should be
        assumed that no documents in the batch were indexed successfully if
        there is an error.

        Retries on 429 too many requests.

        Args:
            documents: The documents to index. In Onyx this is a chunk of a
                document, OpenSearch simply refers to this as a document as
                well.
            tenant_state: The tenant state of the caller.
            update_if_exists: Whether to update the document if it already
                exists. If False, will raise an exception if the document
                already exists. Defaults to False.
            use_create_only: When True, write each chunk with _op_type=create
                (don't overwrite if it already exists) and treat the resulting
                409 as benign. The reindex port uses this so a stale backlog
                write can never clobber a chunk a live/forward writer already
                owns in FUTURE. Default False leaves the write path unchanged.

        Raises:
            Exception: There was an error during the bulk index. This
                includes the case where a document with the same ID already
                exists if update_if_exists is False.
            BulkIndexError: There was an error during the bulk index. This is a
                known specific error type that is raised by the opensearchpy
                library's bulk function.
            OpenSearchIndexError: The number of successful operations reported
                by OpenSearch does not match the number of documents.
        """
        if not documents:
            return
        logger.debug(
            "Bulk indexing %s documents for tenant %s. update_if_exists=%s "
            "use_create_only=%s.",
            len(documents),
            tenant_state.tenant_id,
            update_if_exists,
            use_create_only,
        )
        data = []
        for document in documents:
            document_chunk_id: str = get_opensearch_doc_chunk_id(
                tenant_state=tenant_state,
                document_id=document.document_id,
                chunk_index=document.chunk_index,
                max_chunk_size=document.max_chunk_size,
            )
            body: dict[str, Any] = document.model_dump(exclude_none=True)
            # create-only never overwrites: an existing chunk (a live/forward
            # writer already owns it) comes back as a benign 409.
            if use_create_only:
                op_type = "create"
            else:
                op_type = "index" if update_if_exists else "create"
            data_for_document: dict[str, Any] = {
                "_index": self._index_name,
                "_id": document_chunk_id,
                "_op_type": op_type,
                "_source": body,
            }
            data.append(data_for_document)

        started: float = time.monotonic()
        if use_create_only:
            # a chunk that already exists is owned by a live/forward writer, so
            # the port yields with a benign 409 instead of failing the batch
            successes, errors = bulk(
                self._client,
                data,
                max_retries=3,
                raise_on_error=False,
                raise_on_exception=True,
            )
            benign_conflicts = self._benign_create_conflict_count(errors)
        else:
            # any error fails the batch (the caller may refresh-retry
            # on the BulkIndexError that bulk raises)
            try:
                successes, _ = bulk(
                    self._client,
                    data,
                    max_retries=3,
                    raise_on_error=True,
                    raise_on_exception=True,
                )
            except BulkIndexError as e:
                message = (
                    f"{len(e.errors)} chunk(s) failed to index into {self._index_name}: "
                    f"{_summarize_write_errors(e.errors)}"
                )
                # from None: the cause's text lists every item error. A block
                # skips the caller's refresh-retry, which cannot succeed.
                if f"type={_CLUSTER_BLOCK_ERROR_TYPE}" in message:
                    raise OpenSearchIndexWriteBlockedError(message) from None
                raise SummarizedBulkIndexError(message, e.errors) from None
            benign_conflicts = 0

        _report_written_chunks(
            successes, len(documents) - successes - benign_conflicts, started
        )
        if successes + benign_conflicts != len(documents):
            raise OpenSearchIndexError(
                f"Bulk index for index {self._index_name}: successful operations ({successes}) "
                f"plus benign version conflicts ({benign_conflicts}) does not match the number "
                f"of documents ({len(documents)})."
            )
        logger.debug(
            "Successfully bulk indexed %s documents (%s benign version conflicts).",
            len(documents),
            benign_conflicts,
        )

    def _benign_create_conflict_count(self, errors: list[dict[str, Any]]) -> int:
        """Count benign 409s from create-only writes (the chunk already exists,
        so a live/forward writer owns it and the port yields); raise
        OpenSearchIndexError on any other error.

        opensearch-py exposes no typed model for bulk per-item errors (bulk() ->
        Any, BulkIndexError.errors -> List[Any]); they are raw {op_type: {...}}
        dicts, so we read the fields directly. A create-conflict is keyed under
        "create" (the op_type) and reports status 409 / version_conflict.
        """
        benign = 0
        fatal: list[dict[str, Any]] = []
        for error in errors:
            item = error.get("create") or {}
            err_type = (item.get("error") or {}).get("type", "")
            if (
                item.get("status") == HTTPStatus.CONFLICT
                and err_type == _VERSION_CONFLICT_ERROR_TYPE
            ):
                benign += 1
            else:
                fatal.append(error)
        if fatal:
            raise OpenSearchIndexError(
                f"Failed to bulk index documents for index {self._index_name}. "
                f"{len(fatal)} fatal error(s) occurred: {_summarize_write_errors(fatal)}"
            )
        return benign

    @log_function_time(debug_only=True, include_args=True)
    def delete_document(self, document_chunk_id: str) -> bool:
        """Deletes a document.

        Args:
            document_chunk_id: The OpenSearch ID of the document chunk to
                delete.

        Raises:
            Exception: There was an error deleting the document.

        Returns:
            True if the document was deleted, False if it was not found.
        """
        try:
            logger.debug(
                "Trying to delete document chunk %s from index %s.",
                document_chunk_id,
                self._index_name,
            )
            result = self._client.delete(index=self._index_name, id=document_chunk_id)
        except TransportError as e:
            if e.status_code == 404:
                logger.debug(
                    "Document chunk %s not found in index %s.",
                    document_chunk_id,
                    self._index_name,
                )
                return False
            else:
                raise e

        result_string: str = result.get("result", "")
        match result_string:
            case "deleted":
                logger.debug(
                    "Successfully deleted document chunk %s from index %s.",
                    document_chunk_id,
                    self._index_name,
                )
                return True
            case "not_found":
                logger.debug(
                    "Document chunk %s not found in index %s.",
                    document_chunk_id,
                    self._index_name,
                )
                return False
            case _:
                raise RuntimeError(
                    f'Unknown OpenSearch deletion result: "{result_string}".'
                )

    @log_function_time(debug_only=True)
    def delete_by_query(
        self,
        query_body: dict[str, Any],
        refresh: bool = False,
        max_docs: int | None = None,
    ) -> int:
        """Deletes documents by a query.

        A chunk that another writer changes while the delete runs (a version
        conflict) is not deleted in that pass. The index is then refreshed and
        the delete runs again, so a concurrent update cannot keep a chunk
        alive.

        Args:
            query_body: The body of the query to delete documents by.
            refresh: Refresh the affected shards once the delete completes, so an
                immediate follow-up count/search sees the deletions (they are
                otherwise not visible until the next auto-refresh).
            max_docs: Delete at most this many matching docs, then return. Bounds a
                single call so it can't run past the client's HTTP timeout on a huge
                match set; the caller re-runs until the match set is empty.

        Raises:
            Exception: There was an error deleting the documents, or chunks
                still conflicted after the last pass.

        Returns:
            The number of documents deleted.
        """
        logger.debug(
            "Trying to delete documents by query for index %s.",
            self._index_name,
        )
        params: dict[str, Any] = {
            "index": self._index_name,
            "body": query_body,
            "conflicts": "proceed",
        }
        if refresh:
            params["refresh"] = True
        num_deleted = 0
        version_conflicts = 0
        for _ in range(_DELETE_BY_QUERY_MAX_PASSES):
            if max_docs is not None:
                params["max_docs"] = max_docs - num_deleted
            try:
                result = self._client.delete_by_query(**params)
            except TransportError as e:
                _raise_summarized_by_query_error(e, self._index_name)
            if result.get("timed_out", False):
                raise RuntimeError(
                    f"Delete by query timed out for index {self._index_name}."
                )
            if failures := result.get("failures"):
                raise RuntimeError(
                    f"Failed to delete some or all of the documents for index {self._index_name}: "
                    f"{_summarize_write_errors(failures)}"
                )
            num_deleted += result.get("deleted", 0)
            version_conflicts = result.get("version_conflicts", 0)
            if not version_conflicts or (
                max_docs is not None and num_deleted >= max_docs
            ):
                break
            # The next pass searches only refreshed chunks, and must see the
            # versions the concurrent writer left.
            self.refresh_index()
        else:
            raise RuntimeError(
                f"Delete by query for index {self._index_name} still had "
                f"{version_conflicts} version conflicts after "
                f"{_DELETE_BY_QUERY_MAX_PASSES} passes."
            )

        logger.debug(
            "Successfully deleted %s documents by query for index %s.",
            num_deleted,
            self._index_name,
        )
        return num_deleted

    def update_by_query(self, query_body: dict[str, Any]) -> int:
        """Runs a scripted update on every document matching a query.

        A chunk rewritten while the update runs (a version conflict) is
        skipped, not retried: the caller must only use this for values that
        every other writer of the chunk also sets. The index is refreshed
        afterwards, so a following update-by-query sees this one's writes.

        Raises:
            Exception: There was an error updating the documents.

        Returns:
            The number of documents updated.
        """
        try:
            result = self._client.update_by_query(
                index=self._index_name,
                body=query_body,
                refresh=True,
                conflicts="proceed",
                request_timeout=_UPDATE_BY_QUERY_TIMEOUT_S,
            )
        except TransportError as e:
            _raise_summarized_by_query_error(e, self._index_name)
        if result.get("timed_out", False):
            raise RuntimeError(
                f"Update by query timed out for index {self._index_name}."
            )
        if failures := result.get("failures"):
            raise RuntimeError(
                f"Failed to update some or all of the documents for index {self._index_name}: "
                f"{_summarize_write_errors(failures)}"
            )
        return int(result.get("updated", 0))

    def count_by_query(self, query_body: dict[str, Any]) -> int:
        """Counts documents matching a query for this index (the _count API).

        Used as reclaim's deletion gate (count == 0 means the slice drained), so it
        fails closed: a partial count from shard failures under-reports and could
        falsely green-light deletion, so raise instead of trusting it.
        """
        result = self._client.count(index=self._index_name, body=query_body)
        shards = result.get("_shards", {})
        if shards.get("failed", 0):
            raise RuntimeError(
                f"Count for index {self._index_name} hit shard failures ({shards}); "
                "refusing a partial count as a deletion gate."
            )
        return int(result["count"])

    @log_function_time(
        debug_only=True,
        include_args_subset={
            "document_chunk_id": str,
            "properties_to_update": lambda x: x.keys(),
        },
    )
    def update_document(
        self,
        document_chunk_id: str,
        properties_to_update: dict[str, Any],
        ignore_missing: bool = False,
    ) -> None:
        """Updates an OpenSearch document chunk's properties.

        Args:
            document_chunk_id: The OpenSearch ID of the document chunk to
                update.
            properties_to_update: The properties of the document to update. Each
                property should exist in the schema.
            ignore_missing: If True, silently return instead of raising when the
                document chunk does not exist (OpenSearch responds with a 404).
                Defaults to False.

        Raises:
            Exception: There was an error updating the document.
        """
        logger.debug(
            "Trying to update document chunk %s for index %s.",
            document_chunk_id,
            self._index_name,
        )
        update_body: dict[str, Any] = {"doc": properties_to_update}
        try:
            result = self._client.update(
                index=self._index_name,
                id=document_chunk_id,
                body=update_body,
                _source=False,
            )
        except TransportError as e:
            if ignore_missing and e.status_code == 404:
                logger.debug(
                    "Document chunk %s not found in index %s; ignoring as requested.",
                    document_chunk_id,
                    self._index_name,
                )
                return
            raise
        result_id = result.get("_id", "")
        # Sanity check.
        if result_id != document_chunk_id:
            raise RuntimeError(
                f'Upon trying to update a document, OpenSearch responded with ID "{result_id}" '
                f'instead of "{document_chunk_id}" which is the ID it was given.'
            )
        result_string: str = result.get("result", "")
        match result_string:
            # Sanity check.
            case "updated":
                logger.debug(
                    "Successfully updated document chunk %s for index %s.",
                    document_chunk_id,
                    self._index_name,
                )
                return
            case "noop":
                logger.warning(
                    'OpenSearch reported a no-op when trying to update document with ID "%s".',
                    document_chunk_id,
                )
                return
            case _:
                raise RuntimeError(
                    f'The OpenSearch client returned result "{result_string}" for updating '
                    f'document chunk "{document_chunk_id}". This is unexpected.'
                )

    @log_function_time(
        debug_only=True,
        include_args_subset={
            "document_chunk_ids": len,
            "properties_to_update": lambda x: x.keys(),
        },
    )
    def bulk_update_documents(
        self,
        document_chunk_ids: list[str],
        properties_to_update: dict[str, Any],
        ignore_missing: bool = False,
        surface_document_missing: bool = False,
    ) -> None:
        """Bulk updates OpenSearch document chunks' properties.

        The ``properties_to_update`` is applied to all the document chunks with
        the given IDs.

        Args:
            document_chunk_ids: The OpenSearch IDs of the document chunks to
                update.
            properties_to_update: The properties of the document to update. Each
                property should exist in the schema.
            ignore_missing: If True, document chunks that do not exist
                (OpenSearch reports a 404 ``document_missing_exception``) are
                skipped instead of being treated as fatal errors. Defaults to
                False.
            surface_document_missing: When True and the only fatal errors are 404
                document_missing, raise OpenSearchDocumentMissingError instead of
                OpenSearchUpdateError (FUTURE write during a reindex port).
                Takes precedence over ``ignore_missing``.

        Raises:
            Exception: There was an error during the bulk update.
            BulkIndexError: There was an error during the bulk update. This is a
                known specific error type that is raised by the opensearchpy
                library's bulk function.
            OpenSearchUpdateError: The number of successful operations reported
                by OpenSearch does not match the number of document chunks to
                update, or there was at least one other kind of fatal error for
                a particular document chunk.
            OpenSearchDocumentMissingError: ``surface_document_missing`` was set
                and the only fatal errors were 404 document_missing.
        """
        if not document_chunk_ids:
            return
        logger.debug(
            "Bulk updating %s document chunks for index %s.",
            len(document_chunk_ids),
            self._index_name,
        )
        data = [
            {
                "_index": self._index_name,
                "_id": document_chunk_id,
                "_op_type": "update",
                "doc": properties_to_update,
            }
            for document_chunk_id in document_chunk_ids
        ]
        # max_retries is the number of times to retry a request if we get a 429.
        # We do not raise on error (the default behavior of ``bulk`` is to
        # raise) because we want to attempt to retry certain failed chunks in
        # this function. Raising on exception indicates something went wrong
        # with the entire batch, which we do not consider retryable in this
        # function.
        successes, errors = bulk(
            self._client,
            data,
            max_retries=3,
            raise_on_error=False,
            raise_on_exception=True,
        )

        ignored_missing_count = 0
        missing_chunk_ids: list[str] = []
        if errors:
            retryable_ids = []
            fatal_errors = []
            for error in errors:
                # error is {"update": {...}} since we only issue updates in this
                # function.
                info = error.get("update")
                if info is None:
                    raise OpenSearchUpdateError(
                        "OpenSearch returned a malformed error."
                    )
                status = info.get("status", 0)
                err_obj = info.get("error", {})
                err_type = err_obj.get("type", "") if isinstance(err_obj, dict) else ""

                if (
                    (ignore_missing or surface_document_missing)
                    and status == HTTPStatus.NOT_FOUND
                    and err_type == _DOCUMENT_MISSING_ERROR_TYPE
                ):
                    if surface_document_missing:
                        # doc not in this index yet; surface instead of failing
                        # (FUTURE write during a reindex port)
                        missing_chunk_id = info.get("_id", "")
                        if not missing_chunk_id:
                            raise OpenSearchUpdateError(
                                "OpenSearch returned a document_missing error when trying to bulk "
                                f"update document chunks for index {self._index_name}. Error: {error}. "
                                "The error did not contain an ID however.",
                            )
                        missing_chunk_ids.append(missing_chunk_id)
                    else:
                        # ignore_missing: skip silently (benign indexing race)
                        logger.debug(
                            "Document chunk %s not found in index %s during bulk update; "
                            "ignoring as requested.",
                            info.get("_id", ""),
                            self._index_name,
                        )
                        ignored_missing_count += 1
                elif status >= 500 and err_type in _RETRYABLE_UPDATE_ERROR_TYPES:
                    # We have seen a bug in OpenSearch version 3.4.0 when using
                    # the knn plugin and when derived_source is enabled (the
                    # default), when OpenSearch is under load sometimes updates
                    # fail transiently with these errors. This is retryable, and
                    # we do so once here. This should be fixed in OpenSearch
                    # 3.6.0. See
                    # https://github.com/opensearch-project/k-NN/issues/3191
                    logger.warning(
                        "OpenSearch returned a retryable error when trying to bulk update "
                        "document chunks for index %s. Error: %s. Retrying once.",
                        self._index_name,
                        error,
                    )
                    retryable_id = info.get("_id", "")
                    if not retryable_id:
                        raise OpenSearchUpdateError(
                            "OpenSearch returned a retryable error when trying to bulk update "
                            f"document chunks for index {self._index_name}. Error: {error}. The "
                            "error did not contain an ID however.",
                        )
                    retryable_ids.append(retryable_id)
                else:
                    fatal_errors.append(error)

            if fatal_errors:
                raise OpenSearchUpdateError(
                    f"Failed to bulk update document chunks for index {self._index_name}. "
                    f"{len(fatal_errors)} fatal error(s) occurred: "
                    f"{_summarize_write_errors(fatal_errors)}"
                )

            data = []
            for document_chunk_id in retryable_ids:
                data.append(
                    {
                        "_index": self._index_name,
                        "_id": document_chunk_id,
                        "_op_type": "update",
                        "doc": properties_to_update,
                    }
                )
            # max_retries is the number of times to retry a request if we get a
            # 429.
            # Explicitly raise on error and exception, we will no longer attempt
            # retries.
            new_successes, _ = bulk(
                self._client,
                data,
                max_retries=3,
                raise_on_error=True,
                raise_on_exception=True,
            )
            if new_successes != len(retryable_ids):
                raise OpenSearchUpdateError(
                    "OpenSearch reported no errors during the second bulk update but the number of "
                    f"successful operations ({new_successes}) does not match the number of "
                    f"document chunks retried ({len(retryable_ids)})."
                )
            successes += new_successes

        # ignored-missing are subtracted from the expected total; surfaced-
        # missing are reported separately and not counted as successes.
        expected_successes = len(document_chunk_ids) - ignored_missing_count
        if successes + len(missing_chunk_ids) != expected_successes:
            raise OpenSearchUpdateError(
                f"OpenSearch reported no errors during bulk update but the number of successful "
                f"operations ({successes}) plus missing ({len(missing_chunk_ids)}) does not match "
                f"the number of document chunks ({expected_successes})."
            )
        if missing_chunk_ids:
            raise OpenSearchDocumentMissingError(missing_chunk_ids)
        logger.debug(
            "Successfully bulk updated %s document chunks.", len(document_chunk_ids)
        )

    @log_function_time(debug_only=True, include_args=True)
    def get_document(self, document_chunk_id: str) -> DocumentChunk:
        """Gets an OpenSearch document chunk.

        Will raise an exception if the document chunk is not found.

        Args:
            document_chunk_id: The OpenSearch ID of the document chunk to get.

        Raises:
            Exception: There was an error getting the document. This includes
                the case where the document is not found.

        Returns:
            The document chunk.
        """
        logger.debug(
            "Trying to get document chunk %s from index %s.",
            document_chunk_id,
            self._index_name,
        )
        result = self._client.get(index=self._index_name, id=document_chunk_id)
        found_result: bool = result.get("found", False)
        if not found_result:
            raise RuntimeError(
                f'Document chunk with ID "{document_chunk_id}" was not found.'
            )

        document_chunk_source: dict[str, Any] | None = result.get("_source")
        if not document_chunk_source:
            raise RuntimeError(
                f'Document chunk with ID "{document_chunk_id}" has no data.'
            )

        logger.debug(
            "Successfully got document chunk %s from index %s.",
            document_chunk_id,
            self._index_name,
        )
        return DocumentChunk.model_validate(document_chunk_source)

    @log_function_time(debug_only=True)
    def search(
        self,
        body: dict[str, Any],
        search_pipeline_id: str | None,
        search_type: OpenSearchSearchType = OpenSearchSearchType.UNKNOWN,
        preference: str | None = None,
    ) -> list[SearchHit[DocumentChunkWithoutVectors]]:
        """Searches the index.

        NOTE: Does not return vector fields. In order to take advantage of
        performance benefits, the search body should exclude the schema's vector
        fields.

        TODO(andrei): Ideally we could check that every field in the body is
        present in the index, to avoid a class of runtime bugs that could easily
        be caught during development. Or change the function signature to accept
        a predefined pydantic model of allowed fields.

        Args:
            body: The body of the search request. See the OpenSearch
                documentation for more information on search request bodies.
            search_pipeline_id: The ID of the search pipeline to use. If None,
                the default search pipeline will be used.
            search_type: Label for Prometheus metrics. Does not affect search
                behavior.
            preference: Searches with the same preference string read the
                same shard copies. If None, OpenSearch chooses the copies.

        Raises:
            Exception: There was an error searching the index.

        Returns:
            List of search hits that match the search request.
        """
        logger.debug(
            "Trying to search index %s with search pipeline %s.",
            self._index_name,
            search_pipeline_id,
        )
        hits = self._run_search(
            body=body,
            search_pipeline_id=search_pipeline_id,
            search_type=search_type,
            preference=preference,
        )

        search_hits: list[SearchHit[DocumentChunkWithoutVectors]] = []
        for hit in hits:
            document_chunk_source: dict[str, Any] | None = hit.get("_source")
            if not document_chunk_source:
                raise RuntimeError(
                    f'Document chunk with ID "{hit.get("_id", "")}" has no data.'
                )
            document_chunk_score = hit.get("_score", None)
            match_highlights: dict[str, list[str]] = hit.get("highlight", {})
            explanation: dict[str, Any] | None = hit.get("_explanation", None)
            search_hit = SearchHit[DocumentChunkWithoutVectors](
                document_chunk=DocumentChunkWithoutVectors.model_validate(
                    document_chunk_source
                ),
                score=document_chunk_score,
                match_highlights=match_highlights,
                explanation=explanation,
            )
            search_hits.append(search_hit)
        logger.debug(
            "Successfully searched index %s and got %s hits.",
            self._index_name,
            len(search_hits),
        )
        return search_hits

    def search_for_chunk_keys(
        self,
        body: dict[str, Any],
        search_pipeline_id: str | None,
        search_type: OpenSearchSearchType = OpenSearchSearchType.UNKNOWN,
        preference: str | None = None,
    ) -> list[ChunkKeySearchHit]:
        """Searches the index and returns only the key fields of each hit.

        The body must request the key fields as doc values and no stored
        fields (see DocumentQuery.get_hybrid_search_query with
        chunk_keys_only=True), so the search reads no chunk source.

        Args:
            body: The body of the search request.
            search_pipeline_id: The ID of the search pipeline to use. If None,
                the default search pipeline will be used.
            search_type: Label for Prometheus metrics. Does not affect search
                behavior.
            preference: Searches with the same preference string read the
                same shard copies. If None, OpenSearch chooses the copies.

        Raises:
            Exception: There was an error searching the index, or a hit is
                missing a key field.

        Returns:
            The key fields and score of each hit, in result order.
        """
        if body.get("stored_fields") != "_none_":
            logger.warning(
                'The body of the search request for chunk keys is missing the key, value pair of "stored_fields": '
                '"_none_". This query will therefore read the source of every hit.'
            )
        hits = self._run_search(
            body=body,
            search_pipeline_id=search_pipeline_id,
            search_type=search_type,
            preference=preference,
        )
        chunk_key_hits: list[ChunkKeySearchHit] = []
        for hit in hits:
            fields: dict[str, list[Any]] = hit.get("fields", {})
            try:
                chunk_key_hits.append(
                    ChunkKeySearchHit(
                        document_id=fields[DOCUMENT_ID_FIELD_NAME][0],
                        chunk_index=fields[CHUNK_INDEX_FIELD_NAME][0],
                        max_chunk_size=fields[MAX_CHUNK_SIZE_FIELD_NAME][0],
                        score=hit.get("_score"),
                    )
                )
            except (KeyError, IndexError) as e:
                raise RuntimeError(
                    f"Search hit is missing a chunk key field: {fields}."
                ) from e
        return chunk_key_hits

    def search_for_document_date_keys(
        self,
        body: dict[str, Any],
        date_field_name: str,
        search_type: OpenSearchSearchType,
    ) -> list[ContentMatchKey]:
        """Runs a search whose hits are collapsed to one per document and
        returns each hit's document ID and date.

        The body must request the document ID and `date_field_name` as doc
        values, the date in epoch seconds (see
        DocumentQuery.get_content_match_query).

        Raises:
            Exception: There was an error searching the index, a shard failed,
                or a hit is missing its document ID.
        """
        result = self._run_search_request(
            body=body,
            search_pipeline_id=None,
            search_type=search_type,
            raise_on_shard_failures=True,
        )
        hits, *_ = self._get_hits_and_profile_from_search_result(result)
        key_hits: list[ContentMatchKey] = []
        for hit in hits:
            fields: dict[str, list[Any]] = hit.get("fields", {})
            try:
                document_id = fields[DOCUMENT_ID_FIELD_NAME][0]
            except (KeyError, IndexError) as e:
                raise RuntimeError(
                    f"Search hit is missing its document ID: {fields}."
                ) from e
            # A chunk without the date has no doc value for it.
            dates = fields.get(date_field_name)
            key_hits.append(
                ContentMatchKey(
                    document_id=document_id,
                    date=(
                        datetime.fromtimestamp(int(float(dates[0])), tz=timezone.utc)
                        if dates
                        else None
                    ),
                )
            )
        return key_hits

    def search_for_document_id_page(
        self, body: dict[str, Any], search_type: OpenSearchSearchType
    ) -> DocumentIdPage:
        """Runs a composite aggregation over document IDs and returns one page
        of IDs (see DocumentQuery.get_content_count_query).

        Raises:
            Exception: There was an error searching the index, a shard failed,
                or the result has no such aggregation.
        """
        result = self._run_search_request(
            body=body,
            search_pipeline_id=None,
            search_type=search_type,
            raise_on_shard_failures=True,
        )
        try:
            aggregation = result["aggregations"][DOCUMENT_ID_AGGREGATION_NAME]
        except KeyError as e:
            raise RuntimeError(
                f"Search result is missing the {DOCUMENT_ID_AGGREGATION_NAME} aggregation."
            ) from e
        buckets: list[dict[str, Any]] = aggregation.get("buckets", [])
        after_key: dict[str, str] | None = aggregation.get("after_key")
        return DocumentIdPage(
            document_ids=[
                bucket["key"][DOCUMENT_ID_AGGREGATION_SOURCE] for bucket in buckets
            ],
            after_document_id=(
                after_key[DOCUMENT_ID_AGGREGATION_SOURCE]
                if after_key is not None and buckets
                else None
            ),
        )

    def _run_search(
        self,
        body: dict[str, Any],
        search_pipeline_id: str | None,
        search_type: OpenSearchSearchType,
        preference: str | None = None,
    ) -> list[Any]:
        """Runs a search, records its metrics, and returns the raw hits.

        Searches with the same preference string read the same shard copies.

        Raises:
            Exception: There was an error searching the index, or the search
                timed out.
        """
        result = self._run_search_request(
            body=body,
            search_pipeline_id=search_pipeline_id,
            search_type=search_type,
            preference=preference,
        )
        hits, *_ = self._get_hits_and_profile_from_search_result(result)
        return hits

    def _run_search_request(
        self,
        body: dict[str, Any],
        search_pipeline_id: str | None,
        search_type: OpenSearchSearchType,
        preference: str | None = None,
        raise_on_shard_failures: bool = False,
    ) -> dict[str, Any]:
        """Runs a search, records its metrics, and returns the whole result.

        Raises:
            Exception: There was an error searching the index, the search
                timed out, or a shard failed and raise_on_shard_failures is set.
        """
        result: dict[str, Any]
        params = {"phase_took": "true"}
        if preference is not None:
            params["preference"] = preference
        ctx = self._get_emit_metrics_context_manager(search_type)
        with ctx:
            try:
                t0 = time.perf_counter()
                result = self._client.search(
                    index=self._index_name,
                    search_pipeline=(
                        None
                        if search_pipeline_id is None
                        else OPENSEARCH_INDEX_PREFIX + search_pipeline_id
                    ),
                    body=body,
                    params=params,
                )
                client_duration_s = time.perf_counter() - t0
                _, time_took, timed_out, phase_took, profile = (
                    self._get_hits_and_profile_from_search_result(result)
                )
                # Inside the try/except so that server-side timeouts (which
                # raise inside this helper) land in
                # record_opensearch_search_error and never reach
                # observe_opensearch_search — keeping the latency histograms
                # clean of timed-out queries.
                self._log_search_result_perf(
                    time_took=time_took,
                    timed_out=timed_out,
                    phase_took=phase_took,
                    profile=profile,
                    body=body,
                    search_pipeline_id=search_pipeline_id,
                    raise_on_timeout=True,
                )
                if raise_on_shard_failures:
                    _raise_on_shard_failures(result)
                if self._emit_metrics:
                    observe_opensearch_search(search_type, client_duration_s, time_took)
            except Exception as e:
                if self._emit_metrics:
                    record_opensearch_search_error(
                        search_type,
                        "too_many_clauses"
                        if is_clause_limit_error(e)
                        else type(e).__name__,
                    )
                raise
        return result

    @log_function_time(debug_only=True)
    def search_for_document_ids(
        self,
        body: dict[str, Any],
        search_type: OpenSearchSearchType = OpenSearchSearchType.UNKNOWN,
    ) -> list[str]:
        """Searches the index and returns only document chunk IDs.

        In order to take advantage of the performance benefits of only returning
        IDs, the body should have a key, value pair of "_source": False.
        Otherwise, OpenSearch will return the entire document body and this
        method's performance will be the same as the search method's.

        TODO(andrei): Ideally we could check that every field in the body is
        present in the index, to avoid a class of runtime bugs that could easily
        be caught during development.

        Args:
            body: The body of the search request. See the OpenSearch
                documentation for more information on search request bodies.
                TODO(andrei): Make this a more deep interface; callers shouldn't
                need to know to set _source: False for example.
            search_type: Label for Prometheus metrics. Does not affect search
                behavior.

        Raises:
            Exception: There was an error searching the index.

        Returns:
            List of document chunk IDs that match the search request.
        """
        logger.debug(
            "Trying to search for document chunk IDs in index %s.",
            self._index_name,
        )
        if "_source" not in body or body["_source"] is not False:
            logger.warning(
                "The body of the search request for document chunk IDs is missing the key, "
                'value pair of "_source": False. This query will therefore be inefficient.'
            )

        params = {"phase_took": "true"}
        ctx = self._get_emit_metrics_context_manager(search_type)
        with ctx:
            try:
                t0 = time.perf_counter()
                result: dict[str, Any] = self._client.search(
                    index=self._index_name, body=body, params=params
                )
                client_duration_s = time.perf_counter() - t0
                hits, time_took, timed_out, phase_took, profile = (
                    self._get_hits_and_profile_from_search_result(result)
                )
                # Inside the try/except so that server-side timeouts (which
                # raise inside this helper) land in
                # record_opensearch_search_error and never reach
                # observe_opensearch_search — keeping the latency histograms
                # clean of timed-out queries.
                self._log_search_result_perf(
                    time_took=time_took,
                    timed_out=timed_out,
                    phase_took=phase_took,
                    profile=profile,
                    body=body,
                    raise_on_timeout=True,
                )
                if self._emit_metrics:
                    observe_opensearch_search(search_type, client_duration_s, time_took)
            except Exception as e:
                if self._emit_metrics:
                    record_opensearch_search_error(
                        search_type,
                        "too_many_clauses"
                        if is_clause_limit_error(e)
                        else type(e).__name__,
                    )
                raise

        # TODO(andrei): Implement scroll/point in time for results so that we
        # can return arbitrarily-many IDs.
        if len(hits) == DEFAULT_OPENSEARCH_MAX_RESULT_WINDOW:
            logger.warning(
                "The search request for document chunk IDs returned the maximum number of "
                "results. It is extremely likely that there are more hits in OpenSearch than the "
                "returned results."
            )

        # Extract only the _id field from each hit.
        document_chunk_ids: list[str] = []
        for hit in hits:
            document_chunk_id = hit.get("_id")
            if not document_chunk_id:
                raise RuntimeError(
                    "Received a hit from OpenSearch but the _id field is missing."
                )
            document_chunk_ids.append(document_chunk_id)
        logger.debug(
            "Successfully searched for document chunk IDs in index %s and got %s hits.",
            self._index_name,
            len(document_chunk_ids),
        )
        return document_chunk_ids

    def open_pit(self, keep_alive: str = PIT_KEEP_ALIVE) -> str:
        """Opens a point-in-time (PIT) over this index for a consistent scan.

        The PIT pins the index across searches so concurrent writes don't shift
        the result set. The caller passes the returned id into
        fetch_chunks_for_doc_ids and releases it with close_pit when done.

        Args:
            keep_alive: How long the PIT lives between uses; each search extends
                the lease.

        Raises:
            RuntimeError: OpenSearch returned no pit_id.

        Returns:
            The point-in-time id.
        """
        response = self._client.create_pit(
            index=self._index_name, params={"keep_alive": keep_alive}
        )
        pit_id = response.get("pit_id")
        if not pit_id:
            raise RuntimeError(
                f"create_pit returned no pit_id for index {self._index_name}."
            )
        return pit_id

    def close_pit(self, pit_id: str) -> None:
        """Releases a PIT. Best-effort — a leaked PIT self-expires after keep_alive.

        Args:
            pit_id: The point-in-time id to delete.
        """
        try:
            self._client.delete_pit(body={"pit_id": [pit_id]})
        except NotFoundError:
            pass

    def fetch_chunks_for_doc_ids(
        self,
        pit_id: str,
        doc_ids: list[str],
        *,
        tenant_state: TenantState,
        search_after: list[object] | None = None,
        page_size: int = _PIT_SCAN_PAGE_SIZE,
        keep_alive: str = PIT_KEEP_ALIVE,
        include_content_vector: bool = False,
    ) -> tuple[list[DocumentChunkWithoutVectors], list[object] | None, str]:
        """Fetches one page of regular chunks for a batch of documents from a PIT.

        Filters to regular chunks (max_chunk_size == DEFAULT_MAX_CHUNK_SIZE),
        sorts by (document_id, chunk_index), and pages with search_after.
        Vectors are excluded unless include_content_vector, in which case each
        chunk is a DocumentChunk carrying its stored content vector. If the PIT expired the scan
        re-opens it and retries once.

        Args:
            pit_id: The point-in-time id from open_pit.
            doc_ids: The document ids whose chunks to fetch.
            tenant_state: The tenant state of the caller. Scopes the scan to one
                tenant when multitenant.
            search_after: The sort cursor from the previous page; None for the
                first page.
            page_size: Max chunks per page.
            keep_alive: PIT lease extension applied on each search.

        Raises:
            OpenSearchServerSideTimeout: The search timed out server-side; the
                caller should retry the batch.
            Exception: There was an error searching the index.

        Returns:
            A tuple of (chunks, next_search_after, pit_id_in_use). next_search_after
            is None once the batch is exhausted; pit_id_in_use reflects the new PIT
            when the scan re-opened, so the caller passes it forward.
        """
        if not doc_ids:
            return [], None, pit_id

        # Background scans intentionally skip the user-search metrics/pipeline that
        # search() applies; we still detect a server-side timeout below so a
        # truncated page is never mistaken for the end of the scan.
        try:
            result = self._client.search(
                body=self._pit_scan_body(
                    pit_id,
                    doc_ids,
                    search_after,
                    page_size,
                    keep_alive,
                    tenant_state,
                    include_content_vector,
                )
            )
        except NotFoundError as e:
            if not self._is_pit_expired(e):
                raise
            logger.debug(
                "PIT %s expired mid-scan for index %s; reopening.",
                pit_id,
                self._index_name,
            )
            pit_id = self.open_pit(keep_alive)
            result = self._client.search(
                body=self._pit_scan_body(
                    pit_id,
                    doc_ids,
                    search_after,
                    page_size,
                    keep_alive,
                    tenant_state,
                    include_content_vector,
                )
            )

        if result.get("timed_out"):
            # A timed-out page returns partial hits; treating it as a short page
            # would silently end the scan early, so fail and let the caller retry.
            raise OpenSearchServerSideTimeout(
                f"PIT scan of index {self._index_name} timed out server-side."
            )

        hits: list[dict[str, Any]] = result.get("hits", {}).get("hits", [])
        chunks: list[DocumentChunkWithoutVectors] = []
        last_sort: list[object] | None = None
        for hit in hits:
            source = hit.get("_source")
            if not source:
                raise RuntimeError(
                    f'Document chunk with ID "{hit.get("_id", "")}" has no data.'
                )
            chunks.append(
                DocumentChunk.model_validate(source)
                if include_content_vector
                else DocumentChunkWithoutVectors.model_validate(source)
            )
            last_sort = hit.get("sort")

        # A short page means the batch is exhausted; a full page means resume from
        # the last hit's sort values on the next call.
        next_search_after = last_sort if len(hits) == page_size else None
        return chunks, next_search_after, pit_id

    def iter_chunks_for_doc_ids(
        self,
        doc_ids: list[str],
        *,
        tenant_state: TenantState,
        page_size: int = _PIT_SCAN_PAGE_SIZE,
        keep_alive: str = PIT_KEEP_ALIVE,
        include_content_vector: bool = False,
    ) -> Iterator[list[DocumentChunkWithoutVectors]]:
        """Scans regular chunks for a batch of documents, one page at a time.

        Owns the whole PIT lifecycle: opens it, pages with search_after, re-opens
        transparently on expiry, and always closes it (even if the consumer
        raises). The preferred entry point so callers can't leak a PIT.

        Args:
            doc_ids: The document ids whose chunks to scan.
            tenant_state: The tenant state of the caller. Scopes the scan to one
                tenant when multitenant.
            page_size: Max chunks per page.
            keep_alive: PIT lease extension applied on each search.
            include_content_vector: Return DocumentChunks with their stored
                content vector instead of chunks without vectors.

        Yields:
            One page (list) of chunks at a time.
        """
        if not doc_ids:
            return
        pit_id = self.open_pit(keep_alive)
        try:
            search_after: list[object] | None = None
            while True:
                chunks, search_after, pit_id = self.fetch_chunks_for_doc_ids(
                    pit_id,
                    doc_ids,
                    tenant_state=tenant_state,
                    search_after=search_after,
                    page_size=page_size,
                    keep_alive=keep_alive,
                    include_content_vector=include_content_vector,
                )
                if chunks:
                    yield chunks
                if search_after is None:
                    return
        finally:
            self.close_pit(pit_id)

    def iter_chunks_with_vectors_for_doc_ids(
        self,
        doc_ids: list[str],
        *,
        tenant_state: TenantState,
        page_size: int = _PIT_SCAN_PAGE_SIZE_WITH_VECTORS,
        keep_alive: str = PIT_KEEP_ALIVE,
    ) -> Iterator[list[DocumentChunk]]:
        """iter_chunks_for_doc_ids, with each chunk's stored content vector."""
        for page in self.iter_chunks_for_doc_ids(
            doc_ids,
            tenant_state=tenant_state,
            page_size=page_size,
            keep_alive=keep_alive,
            include_content_vector=True,
        ):
            chunks: list[DocumentChunk] = []
            for chunk in page:
                if not isinstance(chunk, DocumentChunk):
                    raise TypeError(
                        "Bug: chunk scanned with include_content_vector has no vector."
                    )
                chunks.append(chunk)
            yield chunks

    def _pit_scan_body(
        self,
        pit_id: str,
        doc_ids: list[str],
        search_after: list[object] | None,
        page_size: int,
        keep_alive: str,
        tenant_state: TenantState,
        include_content_vector: bool = False,
    ) -> dict[str, Any]:
        """Builds the PIT search body for one page.

        No index= is sent — the PIT pins the index; keep_alive in the pit block
        extends the lease on every page.
        """
        filter_clauses: list[dict[str, Any]] = [
            {"terms": {DOCUMENT_ID_FIELD_NAME: doc_ids}},
            # OpenSearch holds no large/mini chunks today, so this
            # matches everything; kept as a guard if that changes
            {"term": {MAX_CHUNK_SIZE_FIELD_NAME: DEFAULT_MAX_CHUNK_SIZE}},
        ]
        # Only the _id carries a tenant prefix, so the document_id filter alone would
        # match other tenants' chunks.
        if tenant_state.multitenant:
            filter_clauses.append(
                {"term": {TENANT_ID_FIELD_NAME: {"value": tenant_state.tenant_id}}}
            )
        body: dict[str, Any] = {
            "pit": {"id": pit_id, "keep_alive": keep_alive},
            "size": page_size,
            "_source": {
                "excludes": (
                    [TITLE_VECTOR_FIELD_NAME]
                    if include_content_vector
                    else [CONTENT_VECTOR_FIELD_NAME, TITLE_VECTOR_FIELD_NAME]
                )
            },
            "query": {"bool": {"filter": filter_clauses}},
            "sort": [
                {DOCUMENT_ID_FIELD_NAME: "asc"},
                {CHUNK_INDEX_FIELD_NAME: "asc"},
            ],
        }
        if search_after is not None:
            body["search_after"] = search_after
        return body

    @staticmethod
    def _is_pit_expired(error: NotFoundError) -> bool:
        """True if the 404 is an expired/deleted PIT (search_context_missing).

        The type can be nested under root_cause, so match the stringified body.
        """
        return _SEARCH_CONTEXT_MISSING_ERROR_TYPE in str(
            getattr(error, "info", "")  # ods: ignore[getattr]
        ) or _SEARCH_CONTEXT_MISSING_ERROR_TYPE in str(error)

    def get_existing_chunk_ids(self, chunk_ids: list[str]) -> set[str]:
        """Returns the subset of `chunk_ids` that exist in the index.

        Uses the OpenSearch mget API, which fetches documents by _id in one request
        and, unlike a search, sees writes that have not been refreshed yet. Raises on
        transport errors rather than returning an empty set.
        """
        if not chunk_ids:
            return set()

        found: set[str] = set()
        for start in range(0, len(chunk_ids), _MGET_BATCH_SIZE):
            batch = chunk_ids[start : start + _MGET_BATCH_SIZE]
            response = self._client.mget(
                index=self._index_name,
                body={"ids": batch},
                _source=False,
            )
            found.update(
                doc["_id"] for doc in response.get("docs", []) if doc.get("found")
            )
        return found

    def analyze(self, text: str, field: str) -> list[str]:
        """Runs a field's search analyzer on text.

        Raises:
            Exception: There was an error analyzing the text.

        Returns:
            The terms the analyzer produces, in order.
        """
        result: dict[str, Any] = self._client.indices.analyze(
            index=self._index_name, body={"field": field, "text": text}
        )
        return [token["token"] for token in result["tokens"]]

    @log_function_time(debug_only=True)
    def refresh_index(self) -> None:
        """Refreshes the index to make recent changes searchable.

        In OpenSearch, documents are not immediately searchable after indexing.
        This method forces a refresh to make them available for search.

        Raises:
            Exception: There was an error refreshing the index.
        """
        self._client.indices.refresh(index=self._index_name)

    def _get_hits_and_profile_from_search_result(
        self, result: dict[str, Any]
    ) -> tuple[list[Any], int | None, bool | None, dict[str, Any], dict[str, Any]]:
        """Extracts the hits and profiling information from a search result.

        Args:
            result: The search result to extract the hits from.

        Raises:
            Exception: There was an error extracting the hits from the search
                result.

        Returns:
            A tuple containing the hits from the search result, the time taken
                to execute the search in milliseconds, whether the search timed
                out, the time taken to execute each phase of the search, and the
                profile.
        """
        time_took: int | None = result.get("took")
        timed_out: bool | None = result.get("timed_out")
        phase_took: dict[str, Any] = result.get("phase_took", {})
        profile: dict[str, Any] = result.get("profile", {})

        hits_first_layer: dict[str, Any] = result.get("hits", {})
        if not hits_first_layer:
            raise RuntimeError(
                f"Hits field missing from response when trying to search index {self._index_name}."
            )
        hits_second_layer: list[Any] = hits_first_layer.get("hits", [])

        return hits_second_layer, time_took, timed_out, phase_took, profile

    def _log_search_result_perf(
        self,
        time_took: int | None,
        timed_out: bool | None,
        phase_took: dict[str, Any],
        profile: dict[str, Any],
        body: dict[str, Any],
        search_pipeline_id: str | None = None,
        raise_on_timeout: bool = False,
    ) -> None:
        """Logs the performance of a search result.

        Args:
            time_took: The time taken to execute the search in milliseconds.
            timed_out: Whether the search timed out.
            phase_took: The time taken to execute each phase of the search.
            profile: The profile for the search.
            body: The body of the search request for logging.
            search_pipeline_id: The ID of the search pipeline used for the
                search, if any, for logging. Defaults to None.
            raise_on_timeout: Whether to raise an exception if the search timed
                out. Note that the result may still contain useful partial
                results. Defaults to False.

        Raises:
            Exception: If raise_on_timeout is True and the search timed out.
        """
        if time_took and time_took > CLIENT_THRESHOLD_TO_LOG_SLOW_SEARCH_MS:
            logger.warning(
                "OpenSearch client warning: Search for index %s took %s milliseconds.\n"
                "Body: %s\n"
                "Search pipeline ID: %s\n"
                "Phase took: %s\n"
                "Profile: %s\n",
                self._index_name,
                time_took,
                get_new_body_without_vectors(body),
                search_pipeline_id,
                phase_took,
                json.dumps(profile, indent=2),
            )
        if timed_out:
            error_str = f"OpenSearch client error: Search timed out for index {self._index_name}."
            logger.error(error_str)
            if raise_on_timeout:
                raise OpenSearchServerSideTimeout(error_str)

    def _get_emit_metrics_context_manager(
        self, search_type: OpenSearchSearchType
    ) -> AbstractContextManager[None]:
        """
        Returns the OpenSearch search tracking context manager (which bumps the
        attempt counter and the in-flight gauge) if emit_metrics is True,
        otherwise returns a null context manager.
        """
        return (
            track_opensearch_search(search_type)
            if self._emit_metrics
            else nullcontext()
        )


def wait_for_opensearch_with_timeout(
    wait_interval_s: int = 5,
    wait_limit_s: int = 60,
    client: OpenSearchClient | None = None,
) -> bool:
    """Waits for OpenSearch to become ready subject to a timeout.

    Will create a new dummy client if no client is provided. Will close this
    client at the end of the function. Will not close the client if it was
    supplied.

    Args:
        wait_interval_s: The interval in seconds to wait between checks.
            Defaults to 5.
        wait_limit_s: The total timeout in seconds to wait for OpenSearch to
            become ready. Defaults to 60.
        client: The OpenSearch client to use for pinging. If None, a new dummy
            client will be created. Defaults to None.

    Returns:
        True if OpenSearch is ready, False otherwise.
    """
    with nullcontext(client) if client else OpenSearchClient() as client:
        time_start = time.monotonic()
        while True:
            if client.ping():
                logger.info("[OpenSearch] Readiness probe succeeded. Continuing...")
                return True
            time_elapsed = time.monotonic() - time_start
            if time_elapsed > wait_limit_s:
                logger.info(
                    "[OpenSearch] Readiness probe did not succeed within the timeout "
                    "(%s seconds).",
                    wait_limit_s,
                )
                return False
            logger.info(
                "[OpenSearch] Readiness probe ongoing. elapsed=%s timeout=%s",
                format(time_elapsed, ".1f"),
                format(wait_limit_s, ".1f"),
            )
            time.sleep(wait_interval_s)
