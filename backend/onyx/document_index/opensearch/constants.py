import os
from enum import Enum

from pydantic import BaseModel

from onyx.db.enums import VectorQuantization

DEFAULT_MAX_CHUNK_SIZE = 512


DEFAULT_OPENSEARCH_MAX_RESULT_WINDOW = 10_000


ASSUMED_DOCUMENT_AGE_DAYS = 90


EF_CONSTRUCTION = 256
M = 32

DEFAULT_NUM_HYBRID_SUBQUERY_CANDIDATES = int(
    os.environ.get("DEFAULT_NUM_HYBRID_SUBQUERY_CANDIDATES", 500)
)

# Number of vectors to examine to decide the top k neighbors for the HNSW
# method.
# NOTE: "When creating a search query, you must specify k. If you provide both k
# and ef_search, then the larger value is passed to the engine. If ef_search is
# larger than k, you can provide the size parameter to limit the final number of
# results to k." from
# https://docs.opensearch.org/latest/query-dsl/specialized/k-nn/index/#ef_search
EF_SEARCH = DEFAULT_NUM_HYBRID_SUBQUERY_CANDIDATES

STORE_PRELOAD_BASE_EXTENSIONS = ("vex", "doc", "tim", "tip", "dvd", "cfs")
STORE_PRELOAD_VECTOR_EXTENSION_UNQUANTIZED = "vec"
STORE_PRELOAD_VECTOR_EXTENSION_QUANTIZED = "veq"


class LuceneScalarQuantization(BaseModel):
    """Lucene "sq" encoder settings for one VectorQuantization level.

    See https://docs.opensearch.org/latest/vector-search/optimizing-storage/lucene-scalar-quantization/
    """

    model_config = {"frozen": True}

    bits: int
    # A k-NN query on a quantized field gets oversample_factor * k candidates
    # with the quantized vectors, then rescores them with the full-precision
    # vectors. OpenSearch rescores by default only in on_disk mode, so our
    # queries must ask for it. The values are the OpenSearch defaults for 4x
    # (7-bit) and Lucene 32x (1-bit) compression.
    rescore_oversample_factor: float
    min_opensearch_version: tuple[int, int]
    confidence_interval: float | None = None


LUCENE_SCALAR_QUANTIZATION: dict[VectorQuantization, LuceneScalarQuantization] = {
    VectorQuantization.SCALAR_7_BIT: LuceneScalarQuantization(
        bits=7,
        rescore_oversample_factor=1.0,
        min_opensearch_version=(2, 16),
        confidence_interval=1.0,
    ),
    VectorQuantization.SCALAR_1_BIT: LuceneScalarQuantization(
        bits=1, rescore_oversample_factor=2.0, min_opensearch_version=(3, 6)
    ),
}


DOCUMENT_ID_AGGREGATION_NAME = "document_ids"
DOCUMENT_ID_AGGREGATION_SOURCE = "document_id"


class OpenSearchSearchType(str, Enum):
    """Search type label used for Prometheus metrics."""

    HYBRID = "hybrid"
    HYBRID_FETCH = "hybrid_fetch"
    KEYWORD = "keyword"
    SEMANTIC = "semantic"
    RANDOM = "random"
    DOC_ID_RETRIEVAL = "doc_id_retrieval"
    CC_PAIR_ACCESS_SHADOW = "cc_pair_access_shadow"
    CONTENT_MATCH = "content_match"
    CONTENT_COUNT = "content_count"
    PRE_SWAP_WARMUP = "pre_swap_warmup"
    UNKNOWN = "unknown"


class HybridSearchNormalizationPipeline(Enum):
    MIN_MAX = 1
    # NOTE: Using z-score normalization is better for hybrid search from a
    # theoretical standpoint. Empirically on a small dataset of up to 10K docs,
    # it's not very different. Likely more impactful at scale.
    # https://opensearch.org/blog/introducing-the-z-score-normalization-technique-for-hybrid-search/
    ZSCORE = 2


HYBRID_SEARCH_NORMALIZATION_PIPELINE: HybridSearchNormalizationPipeline = (
    HybridSearchNormalizationPipeline(
        int(os.environ["HYBRID_SEARCH_NORMALIZATION_PIPELINE"])
    )
    if os.environ.get("HYBRID_SEARCH_NORMALIZATION_PIPELINE", None) is not None
    else HybridSearchNormalizationPipeline.MIN_MAX
)

RESOURCE_CHECK_INTERVAL_SECONDS = 5 * 60
RESOURCE_CHECK_TIMEOUT_SECONDS = 3
