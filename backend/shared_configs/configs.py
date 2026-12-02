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


def _positive_int_env_or_none(name: str, default: int) -> int | None:
    """Parse a positive int env var: ``default`` when unset, ``None`` when it
    is not a positive integer. A bad value is logged, so it does not stop the
    import of this module; the caller reads ``None`` as no limit."""
    raw = os.environ.get(name)
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        value = 0
    if value > 0:
        return value
    logging.getLogger(__name__).error(
        "%s=%r is not a positive integer; the limit is off", name, raw
    )
    return None


# Used for logging
SLACK_CHANNEL_ID = "channel_id"

# Skip model warmup at startup
# Default to True (skip warmup) if not set, otherwise respect the value
SKIP_WARM_UP = os.environ.get("SKIP_WARM_UP", "true").lower() == "true"

# Check if model server is disabled
DISABLE_MODEL_SERVER = os.environ.get("DISABLE_MODEL_SERVER", "").lower() == "true"

# If model server is disabled, use "disabled" as host to trigger proper handling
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
# Model server for indexing should use a separate one to not allow indexing to introduce delay
# for inference
INDEXING_MODEL_SERVER_PORT = int(
    os.environ.get("INDEXING_MODEL_SERVER_PORT") or MODEL_SERVER_PORT
)

# Onyx custom Deep Learning Models
CONNECTOR_CLASSIFIER_MODEL_REPO = "Danswer/filter-extraction-model"
CONNECTOR_CLASSIFIER_MODEL_TAG = "1.0.0"
INTENT_MODEL_VERSION = "onyx-dot-app/hybrid-intent-token-classifier"
# Fresh-install default self-hosted model, baked into the model-server image.
DEFAULT_DOCUMENT_ENCODER_MODEL = "ibm-granite/granite-embedding-97m-multilingual-r2"
# INTENT_MODEL_TAG = "v1.0.3"
INTENT_MODEL_TAG: str | None = None
# Bi-Encoder, other details
DOC_EMBEDDING_CONTEXT_SIZE = 512

# Used to distinguish alternative indices
ALT_INDEX_SUFFIX = "__danswer_alt_index"

# Used for loading defaults for automatic deployments and dev flows
# For local, use: mixedbread-ai/mxbai-rerank-xsmall-v1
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

# This controls the minimum number of pytorch "threads" to allocate to the embedding
# model. If torch finds more threads on its own, this value is not used.
MIN_THREADS_ML_MODELS = int(os.environ.get("MIN_THREADS_ML_MODELS") or 1)

# Model server that has indexing only set will throw exception if used for reranking
# or intent classification
INDEXING_ONLY = os.environ.get("INDEXING_ONLY", "").lower() == "true"

# The process needs to have this for the log file to write to
# otherwise, it will not create additional log files
# This should just be the filename base without extension or path.
LOG_FILE_NAME = os.environ.get("LOG_FILE_NAME") or "onyx"

# Enable generating persistent log files for local dev environments
DEV_LOGGING_ENABLED = os.environ.get("DEV_LOGGING_ENABLED", "").lower() == "true"
# File logging is on by default. Set LOG_TO_FILE=false to disable it for a given
# pod/process — it then logs to stdout only (e.g. read-only-root containers where
# /var/log/onyx isn't writable).
LOG_TO_FILE = os.environ.get("LOG_TO_FILE", "true").lower() != "false"
# notset, debug, info, notice, warning, error, or critical
LOG_LEVEL = os.environ.get("LOG_LEVEL") or "info"
# Chatty third-party libraries (LiteLLM, httpcore, botocore, ...) are capped at
# INFO even when LOG_LEVEL=debug — LiteLLM alone emits several DEBUG records per
# streamed token. Set LOG_THIRD_PARTY_DEBUG=true to let them log at LOG_LEVEL.
LOG_THIRD_PARTY_DEBUG = os.environ.get("LOG_THIRD_PARTY_DEBUG", "").lower() == "true"

# Log output format: "plain" (human-readable text, default) or "json" (structured
# single-line JSON, suitable for container log aggregators). When "json", context
# such as tenant/request/task ids are emitted as discrete fields rather than being
# prefixed into the message string.
LOG_FORMAT = (os.environ.get("LOG_FORMAT") or "plain").lower()
JSON_LOGGING = LOG_FORMAT == "json"

# Timeout for API-based embedding models
# NOTE: does not apply for Google VertexAI, since the python client doesn't
# allow us to specify a custom timeout
API_BASED_EMBEDDING_TIMEOUT = int(os.environ.get("API_BASED_EMBEDDING_TIMEOUT", "600"))

# Timeouts for requests to the self-hosted model server (embedding / rerank /
# intent). The connect timeout fails fast on an unreachable server; the read
# timeout bounds silent hangs — without one, a model-server pod restarting
# mid-request leaves the calling worker thread blocked forever inside
# requests.post (observed wedging every docprocessing thread for hours during
# an upgrade). Reads are generous because CPU embedding of large batches can
# legitimately take minutes.
MODEL_SERVER_CONNECT_TIMEOUT = int(os.environ.get("MODEL_SERVER_CONNECT_TIMEOUT", "30"))
MODEL_SERVER_READ_TIMEOUT = int(os.environ.get("MODEL_SERVER_READ_TIMEOUT", "600"))

# Local batch size for VertexAI embedding models currently calibrated for item size of 512 tokens
# NOTE: increasing this value may lead to API errors due to token limit exhaustion per call.
VERTEXAI_EMBEDDING_LOCAL_BATCH_SIZE = int(
    os.environ.get("VERTEXAI_EMBEDDING_LOCAL_BATCH_SIZE", "50")
)

# Gemini Embedding 2 requests in flight: the max is per process, and each
# project and model starts at the initial value, then adapts to rate limits.
VERTEXAI_EMBEDDING_MAX_CONCURRENCY = max(
    1, _int_env_or_default("VERTEXAI_EMBEDDING_MAX_CONCURRENCY", 128)
)
VERTEXAI_EMBEDDING_INITIAL_CONCURRENCY = max(
    1, _int_env_or_default("VERTEXAI_EMBEDDING_INITIAL_CONCURRENCY", 16)
)

# Only used for OpenAI
OPENAI_EMBEDDING_TIMEOUT = int(
    os.environ.get("OPENAI_EMBEDDING_TIMEOUT", API_BASED_EMBEDDING_TIMEOUT)
)

# Whether or not to strictly enforce token limit for chunking.
STRICT_CHUNK_TOKEN_LIMIT = (
    os.environ.get("STRICT_CHUNK_TOKEN_LIMIT", "").lower() == "true"
)

# Set up Sentry integration (for error logging)
SENTRY_DSN = os.environ.get("SENTRY_DSN")

# Celery task spans dominate ingestion volume (~94%), so default celery
# tracing to 0. Web/API traces stay at a small non-zero rate so http.server
# traces remain available. Both are env-tunable without a code change.
SENTRY_TRACES_SAMPLE_RATE = float(os.environ.get("SENTRY_TRACES_SAMPLE_RATE", "0.01"))
SENTRY_CELERY_TRACES_SAMPLE_RATE = float(
    os.environ.get("SENTRY_CELERY_TRACES_SAMPLE_RATE", "0.0")
)


# Fields which should only be set on new search setting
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
    # Part of the index mapping; a change needs a reindex into a new index.
    "vector_quantization",
    # Immutable per settings id; server-controlled, never set via update.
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
        # If the environment variable is empty, allow all origins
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


# Multi-tenancy configuration
MULTI_TENANT = os.environ.get("MULTI_TENANT", "").lower() == "true"

# Deployment identity. The multi-tenant app runs as cloud or as the playground,
# nothing else. False keeps every cloud behaviour unchanged.
IS_PLAYGROUND = os.environ.get("IS_PLAYGROUND", "").lower() == "true"

# Air-gapped deployment: no outbound calls to onyx-controlled endpoints
# (recommended-models sync, remote model catalog lookup, release notes).
# Inbound traffic and user-configured integrations are unaffected.
ONYX_AIRGAPPED = os.environ.get("ONYX_AIRGAPPED", "").lower() == "true"

# How often to check GitHub for updated onyx-published LLM config
# (recommended-models, remote model catalog sections).
AUTO_LLM_UPDATE_INTERVAL_SECONDS = int(
    os.environ.get("AUTO_LLM_UPDATE_INTERVAL_SECONDS", 1800)  # 30 minutes
)

# Outside this file, should almost always use `POSTGRES_DEFAULT_SCHEMA` unless you
# have a very good reason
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


# Prefix used for all tenant ids
TENANT_ID_PREFIX = "tenant_"
# Schema the rollout job keeps at head and dumps into the snapshot that new tenants
# are cloned from. Migrated and re-encrypted like a tenant, never scheduled work
# or assigned a user.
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

#####
# Usage Limits Configuration (meant for cloud, off by default for self-hosted)
#####
# Whether usage limits are enforced (defaults to MULTI_TENANT value)
_USAGE_LIMITS_ENABLED_RAW = os.environ.get("USAGE_LIMITS_ENABLED")
if _USAGE_LIMITS_ENABLED_RAW is not None:
    USAGE_LIMITS_ENABLED = _USAGE_LIMITS_ENABLED_RAW.lower() == "true"
else:
    # Default: enabled on cloud (MULTI_TENANT), disabled for self-hosted
    USAGE_LIMITS_ENABLED = MULTI_TENANT

# Usage limit window in seconds (default: 1 week = 604800 seconds)
USAGE_LIMIT_WINDOW_SECONDS = int(os.environ.get("USAGE_LIMIT_WINDOW_SECONDS", "604800"))

# Per-week LLM usage cost limits in cents (e.g., 1000 = $10.00)
# Trial users get lower limits than paid users
USAGE_LIMIT_LLM_COST_CENTS_TRIAL = int(
    os.environ.get("USAGE_LIMIT_LLM_COST_CENTS_TRIAL", "3200")  # $32.00 default
)
USAGE_LIMIT_LLM_COST_CENTS_PAID = int(
    os.environ.get("USAGE_LIMIT_LLM_COST_CENTS_PAID", "6400")  # $64.00 default
)

# Per-week chunks indexed limits
USAGE_LIMIT_CHUNKS_INDEXED_TRIAL = int(
    os.environ.get("USAGE_LIMIT_CHUNKS_INDEXED_TRIAL", 400_000)
)
USAGE_LIMIT_CHUNKS_INDEXED_PAID = int(
    os.environ.get("USAGE_LIMIT_CHUNKS_INDEXED_PAID", 4_000_000)
)

# Per-week API calls using API keys or Personal Access Tokens
USAGE_LIMIT_API_CALLS_TRIAL = int(os.environ.get("USAGE_LIMIT_API_CALLS_TRIAL", "0"))
USAGE_LIMIT_API_CALLS_PAID = int(os.environ.get("USAGE_LIMIT_API_CALLS_PAID", "40000"))

# Per-week non-streaming API calls (more expensive, so lower limits)
USAGE_LIMIT_NON_STREAMING_CALLS_TRIAL = int(
    os.environ.get("USAGE_LIMIT_NON_STREAMING_CALLS_TRIAL", "0")
)
USAGE_LIMIT_NON_STREAMING_CALLS_PAID = int(
    os.environ.get("USAGE_LIMIT_NON_STREAMING_CALLS_PAID", "160")
)

# Playground amounts (used only when IS_PLAYGROUND). Cost is per 7 days from the
# tenant's trial start; chunks are for the whole trial.
USAGE_LIMIT_LLM_COST_CENTS_PLAYGROUND = int(
    os.environ.get("USAGE_LIMIT_LLM_COST_CENTS_PLAYGROUND", "5000")  # $50.00
)
USAGE_LIMIT_CHUNKS_INDEXED_PLAYGROUND = int(
    os.environ.get("USAGE_LIMIT_CHUNKS_INDEXED_PLAYGROUND", "400000")
)
# Images each user may generate in chat for the whole trial.
USAGE_LIMIT_IMAGE_GENERATIONS_PER_USER_PLAYGROUND = int(
    os.environ.get("USAGE_LIMIT_IMAGE_GENERATIONS_PER_USER_PLAYGROUND", "5")
)
# Chat messages each playground user may send for the whole trial. A user's
# count only; anonymous and service-account messages fall under the spend limit.
USAGE_LIMIT_MESSAGES_PER_USER_PLAYGROUND = int(
    os.environ.get("USAGE_LIMIT_MESSAGES_PER_USER_PLAYGROUND", "100")
)
# Deep research runs each playground user may start for the whole trial.
USAGE_LIMIT_DEEP_RESEARCH_RUNS_PER_USER_PLAYGROUND = int(
    os.environ.get("USAGE_LIMIT_DEEP_RESEARCH_RUNS_PER_USER_PLAYGROUND", "3")
)
# Connectors a playground tenant may set up, for the whole trial.
USAGE_LIMIT_CONNECTORS_PLAYGROUND = int(
    os.environ.get("USAGE_LIMIT_CONNECTORS_PLAYGROUND", "5")
)
# Pages a web connector's sitemap may list on the playground.
PLAYGROUND_SITEMAP_PAGES_PER_CONNECTOR = int(
    os.environ.get("PLAYGROUND_SITEMAP_PAGES_PER_CONNECTOR", "200")
)
# Megabytes of uploaded files a playground tenant may store, for the whole trial.
USAGE_LIMIT_STORAGE_MB_PLAYGROUND = int(
    os.environ.get("USAGE_LIMIT_STORAGE_MB_PLAYGROUND", "2048")
)
# MCP servers and custom APIs (OpenAPI or GraphQL) a playground tenant may add.
USAGE_LIMIT_MCP_SERVERS_PLAYGROUND = int(
    os.environ.get("USAGE_LIMIT_MCP_SERVERS_PLAYGROUND", "5")
)
USAGE_LIMIT_CUSTOM_APIS_PLAYGROUND = int(
    os.environ.get("USAGE_LIMIT_CUSTOM_APIS_PLAYGROUND", "5")
)
# Outbound action calls (MCP, custom API and catalog app actions) a playground
# tenant may make in one minute.
PLAYGROUND_ACTION_CALLS_PER_MINUTE = _positive_int_env_or_none(
    "PLAYGROUND_ACTION_CALLS_PER_MINUTE", 60
)
# Megabytes one file uploaded to a File connector may have on the playground;
# each file in a zip counts on its own.
PLAYGROUND_CONNECTOR_FILE_MAX_MB = int(
    os.environ.get("PLAYGROUND_CONNECTOR_FILE_MAX_MB", "100")
)

# Playground model price limits, in USD per million output tokens (used only
# when IS_PLAYGROUND). The playground offers a recommended model only if it costs
# at most the first; a provider's default may cost at most the second. Read at
# startup, so a change takes effect after the pods restart.
PLAYGROUND_MAX_OUTPUT_COST_PER_MTOK = float(
    os.environ.get("PLAYGROUND_MAX_OUTPUT_COST_PER_MTOK", "20")
)
PLAYGROUND_DEFAULT_MAX_OUTPUT_COST_PER_MTOK = float(
    os.environ.get("PLAYGROUND_DEFAULT_MAX_OUTPUT_COST_PER_MTOK", "10")
)
