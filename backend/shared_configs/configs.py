import logging
import os
from typing import Any, List
from urllib.parse import urlparse


def _int_env_or_default(name: str, default: int) -> int:
    """Parse an int env var: ``default`` when unset or not an integer. A bad
    value is logged, so it does not stop the import of this module."""
    raw = os.environ.get(name)
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        logging.getLogger(__name__).error(
            "%s=%r is not an integer; using %d", name, raw, default
        )
        return default


SLACK_CHANNEL_ID = "channel_id"

SKIP_WARM_UP = os.environ.get("SKIP_WARM_UP", "true").lower() == "true"

DISABLE_MODEL_SERVER = os.environ.get("DISABLE_MODEL_SERVER", "").lower() == "true"

if DISABLE_MODEL_SERVER:
    MODEL_SERVER_HOST = "disabled"
    MODEL_SERVER_ALLOWED_HOST = "disabled"
    INDEXING_MODEL_SERVER_HOST = "disabled"
else:
    MODEL_SERVER_HOST = os.environ.get("MODEL_SERVER_HOST") or "localhost"
    MODEL_SERVER_ALLOWED_HOST = os.environ.get("MODEL_SERVER_HOST") or "0.0.0.0"  # noqa: S104 — model server allowed-host default; intentional for containerized deployment
    INDEXING_MODEL_SERVER_HOST = (
        os.environ.get("INDEXING_MODEL_SERVER_HOST") or MODEL_SERVER_HOST
    )

MODEL_SERVER_PORT = int(os.environ.get("MODEL_SERVER_PORT") or "9000")
INDEXING_MODEL_SERVER_PORT = int(
    os.environ.get("INDEXING_MODEL_SERVER_PORT") or MODEL_SERVER_PORT
)

CONNECTOR_CLASSIFIER_MODEL_REPO = "Danswer/filter-extraction-model"
CONNECTOR_CLASSIFIER_MODEL_TAG = "1.0.0"
INTENT_MODEL_VERSION = "onyx-dot-app/hybrid-intent-token-classifier"
DEFAULT_DOCUMENT_ENCODER_MODEL = "ibm-granite/granite-embedding-97m-multilingual-r2"
INTENT_MODEL_TAG: str | None = None
DOC_EMBEDDING_CONTEXT_SIZE = 512

ALT_INDEX_SUFFIX = "__danswer_alt_index"

DEFAULT_CROSS_ENCODER_MODEL_NAME = (
    os.environ.get("DEFAULT_CROSS_ENCODER_MODEL_NAME") or None
)
DEFAULT_CROSS_ENCODER_API_KEY = os.environ.get("DEFAULT_CROSS_ENCODER_API_KEY") or None
DEFAULT_CROSS_ENCODER_PROVIDER_TYPE = (
    os.environ.get("DEFAULT_CROSS_ENCODER_PROVIDER_TYPE") or None
)
DISABLE_RERANK_FOR_STREAMING = (
    os.environ.get("DISABLE_RERANK_FOR_STREAMING", "").lower() == "true"
)

MIN_THREADS_ML_MODELS = int(os.environ.get("MIN_THREADS_ML_MODELS") or 1)

INDEXING_ONLY = os.environ.get("INDEXING_ONLY", "").lower() == "true"

LOG_FILE_NAME = os.environ.get("LOG_FILE_NAME") or "onyx"

DEV_LOGGING_ENABLED = os.environ.get("DEV_LOGGING_ENABLED", "").lower() == "true"
LOG_TO_FILE = os.environ.get("LOG_TO_FILE", "true").lower() != "false"
LOG_LEVEL = os.environ.get("LOG_LEVEL") or "info"
LOG_THIRD_PARTY_DEBUG = os.environ.get("LOG_THIRD_PARTY_DEBUG", "").lower() == "true"

LOG_FORMAT = (os.environ.get("LOG_FORMAT") or "plain").lower()
JSON_LOGGING = LOG_FORMAT == "json"

API_BASED_EMBEDDING_TIMEOUT = int(os.environ.get("API_BASED_EMBEDDING_TIMEOUT", "600"))

MODEL_SERVER_CONNECT_TIMEOUT = int(os.environ.get("MODEL_SERVER_CONNECT_TIMEOUT", "30"))
MODEL_SERVER_READ_TIMEOUT = int(os.environ.get("MODEL_SERVER_READ_TIMEOUT", "600"))

VERTEXAI_EMBEDDING_LOCAL_BATCH_SIZE = int(
    os.environ.get("VERTEXAI_EMBEDDING_LOCAL_BATCH_SIZE", "50")
)

VERTEXAI_EMBEDDING_MAX_CONCURRENCY = max(
    1, _int_env_or_default("VERTEXAI_EMBEDDING_MAX_CONCURRENCY", 128)
)
VERTEXAI_EMBEDDING_INITIAL_CONCURRENCY = max(
    1, _int_env_or_default("VERTEXAI_EMBEDDING_INITIAL_CONCURRENCY", 16)
)

OPENAI_EMBEDDING_TIMEOUT = int(
    os.environ.get("OPENAI_EMBEDDING_TIMEOUT", API_BASED_EMBEDDING_TIMEOUT)
)

STRICT_CHUNK_TOKEN_LIMIT = (
    os.environ.get("STRICT_CHUNK_TOKEN_LIMIT", "").lower() == "true"
)

SENTRY_DSN = os.environ.get("SENTRY_DSN")

SENTRY_TRACES_SAMPLE_RATE = float(os.environ.get("SENTRY_TRACES_SAMPLE_RATE", "0.01"))
SENTRY_CELERY_TRACES_SAMPLE_RATE = float(
    os.environ.get("SENTRY_CELERY_TRACES_SAMPLE_RATE", "0.0")
)


PRESERVED_SEARCH_FIELDS = [
    "id",
    "provider_type",
    "api_key",
    "model_name",
    "api_url",
    "index_name",
    "multipass_indexing",
    "enable_contextual_rag",
    "model_dim",
    "normalize",
    "passage_prefix",
    "query_prefix",
    "vector_quantization",
    "use_port_flow",
]


def validate_cors_origin(origin: str) -> None:
    parsed = urlparse(origin)
    if parsed.scheme not in ["http", "https"] or not parsed.netloc:
        raise ValueError(f"Invalid CORS origin: '{origin}'")


# Examples of valid values for the environment variable:
# - "" (allow all origins, credentials disabled)
# - "http://example.com" (single origin)
# - "http://example.com,https://example.org" (multiple origins)
# - "*" (allow all origins, credentials disabled)
CORS_ALLOWED_ORIGIN_ENV = os.environ.get("CORS_ALLOWED_ORIGIN", "")


def parse_cors_allowed_origins(env_value: str) -> List[str]:
    origins = [origin.strip() for origin in env_value.split(",") if origin.strip()]
    if not origins:
        return ["*"]
    for origin in origins:
        if origin != "*":
            validate_cors_origin(origin)
    return origins


def cors_allow_credentials(allowed_origins: List[str]) -> bool:
    # A wildcard origin must never be paired with allow_credentials=True:
    # browsers reject "Access-Control-Allow-Origin: *" on credentialed
    # responses, and Starlette compensates by echoing arbitrary request
    # Origins on preflights, which would let any site make credentialed
    # (cookie-authenticated) cross-origin requests.
    return "*" not in allowed_origins


CORS_ALLOWED_ORIGIN: List[str] = parse_cors_allowed_origins(CORS_ALLOWED_ORIGIN_ENV)
CORS_ALLOW_CREDENTIALS: bool = cors_allow_credentials(CORS_ALLOWED_ORIGIN)


MULTI_TENANT = os.environ.get("MULTI_TENANT", "").lower() == "true"

IS_PLAYGROUND = os.environ.get("IS_PLAYGROUND", "").lower() == "true"

ONYX_AIRGAPPED = os.environ.get("ONYX_AIRGAPPED", "").lower() == "true"

AUTO_LLM_UPDATE_INTERVAL_SECONDS = int(
    os.environ.get("AUTO_LLM_UPDATE_INTERVAL_SECONDS", 1800)
)

POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE = "public"
POSTGRES_DEFAULT_SCHEMA = (
    os.environ.get("POSTGRES_DEFAULT_SCHEMA") or POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE
)
DEFAULT_REDIS_PREFIX = os.environ.get("DEFAULT_REDIS_PREFIX") or "default"


async def async_return_default_schema(
    *args: Any,  # noqa: ARG001
    **kwargs: Any,  # noqa: ARG001
) -> str:
    return POSTGRES_DEFAULT_SCHEMA


TENANT_ID_PREFIX = "tenant_"
TENANT_TEMPLATE_SCHEMA = f"{TENANT_ID_PREFIX}template"

DISALLOWED_SLACK_BOT_TENANT_IDS = os.environ.get("DISALLOWED_SLACK_BOT_TENANT_IDS")
DISALLOWED_SLACK_BOT_TENANT_LIST = (
    [
        tenant.strip()
        for tenant in DISALLOWED_SLACK_BOT_TENANT_IDS.split(",")
        if tenant.strip()
    ]
    if DISALLOWED_SLACK_BOT_TENANT_IDS
    else None
)

IGNORED_SYNCING_TENANT_IDS = os.environ.get("IGNORED_SYNCING_TENANT_IDS")
IGNORED_SYNCING_TENANT_LIST = (
    [
        tenant.strip()
        for tenant in IGNORED_SYNCING_TENANT_IDS.split(",")
        if tenant.strip()
    ]
    if IGNORED_SYNCING_TENANT_IDS
    else None
)

_USAGE_LIMITS_ENABLED_RAW = os.environ.get("USAGE_LIMITS_ENABLED")
if _USAGE_LIMITS_ENABLED_RAW is not None:
    USAGE_LIMITS_ENABLED = _USAGE_LIMITS_ENABLED_RAW.lower() == "true"
else:
    USAGE_LIMITS_ENABLED = MULTI_TENANT

USAGE_LIMIT_WINDOW_SECONDS = int(os.environ.get("USAGE_LIMIT_WINDOW_SECONDS", "604800"))

USAGE_LIMIT_LLM_COST_CENTS_TRIAL = int(
    os.environ.get("USAGE_LIMIT_LLM_COST_CENTS_TRIAL", "3200")
)
USAGE_LIMIT_LLM_COST_CENTS_PAID = int(
    os.environ.get("USAGE_LIMIT_LLM_COST_CENTS_PAID", "6400")
)

USAGE_LIMIT_CHUNKS_INDEXED_TRIAL = int(
    os.environ.get("USAGE_LIMIT_CHUNKS_INDEXED_TRIAL", 400_000)
)
USAGE_LIMIT_CHUNKS_INDEXED_PAID = int(
    os.environ.get("USAGE_LIMIT_CHUNKS_INDEXED_PAID", 4_000_000)
)

USAGE_LIMIT_API_CALLS_TRIAL = int(os.environ.get("USAGE_LIMIT_API_CALLS_TRIAL", "0"))
USAGE_LIMIT_API_CALLS_PAID = int(os.environ.get("USAGE_LIMIT_API_CALLS_PAID", "40000"))

USAGE_LIMIT_NON_STREAMING_CALLS_TRIAL = int(
    os.environ.get("USAGE_LIMIT_NON_STREAMING_CALLS_TRIAL", "0")
)
USAGE_LIMIT_NON_STREAMING_CALLS_PAID = int(
    os.environ.get("USAGE_LIMIT_NON_STREAMING_CALLS_PAID", "160")
)

USAGE_LIMIT_LLM_COST_CENTS_PLAYGROUND = int(
    os.environ.get("USAGE_LIMIT_LLM_COST_CENTS_PLAYGROUND", "5000")
)
USAGE_LIMIT_CHUNKS_INDEXED_PLAYGROUND = int(
    os.environ.get("USAGE_LIMIT_CHUNKS_INDEXED_PLAYGROUND", "400000")
)
USAGE_LIMIT_IMAGE_GENERATIONS_PER_USER_PLAYGROUND = int(
    os.environ.get("USAGE_LIMIT_IMAGE_GENERATIONS_PER_USER_PLAYGROUND", "5")
)
USAGE_LIMIT_MESSAGES_PER_USER_PLAYGROUND = int(
    os.environ.get("USAGE_LIMIT_MESSAGES_PER_USER_PLAYGROUND", "100")
)
USAGE_LIMIT_DEEP_RESEARCH_RUNS_PER_USER_PLAYGROUND = int(
    os.environ.get("USAGE_LIMIT_DEEP_RESEARCH_RUNS_PER_USER_PLAYGROUND", "3")
)
USAGE_LIMIT_CONNECTORS_PLAYGROUND = int(
    os.environ.get("USAGE_LIMIT_CONNECTORS_PLAYGROUND", "5")
)
PLAYGROUND_SITEMAP_PAGES_PER_CONNECTOR = int(
    os.environ.get("PLAYGROUND_SITEMAP_PAGES_PER_CONNECTOR", "200")
)
USAGE_LIMIT_STORAGE_MB_PLAYGROUND = int(
    os.environ.get("USAGE_LIMIT_STORAGE_MB_PLAYGROUND", "2048")
)
USAGE_LIMIT_MCP_SERVERS_PLAYGROUND = int(
    os.environ.get("USAGE_LIMIT_MCP_SERVERS_PLAYGROUND", "5")
)
USAGE_LIMIT_CUSTOM_APIS_PLAYGROUND = int(
    os.environ.get("USAGE_LIMIT_CUSTOM_APIS_PLAYGROUND", "5")
)
PLAYGROUND_ACTION_CALLS_PER_MINUTE = max(
    1, _int_env_or_default("PLAYGROUND_ACTION_CALLS_PER_MINUTE", 60)
)
PLAYGROUND_CONNECTOR_FILE_MAX_MB = int(
    os.environ.get("PLAYGROUND_CONNECTOR_FILE_MAX_MB", "100")
)

PLAYGROUND_MAX_OUTPUT_COST_PER_MTOK = float(
    os.environ.get("PLAYGROUND_MAX_OUTPUT_COST_PER_MTOK", "20")
)
PLAYGROUND_DEFAULT_MAX_OUTPUT_COST_PER_MTOK = float(
    os.environ.get("PLAYGROUND_DEFAULT_MAX_OUTPUT_COST_PER_MTOK", "10")
)
