import json
import math
import os
import urllib.parse
from datetime import datetime, timezone
from typing import cast

from onyx.configs.constants import (
    AuthBackend,
    CacheBackendType,
    FileStoreType,
    HtmlBasedConnectorTransformLinksStrategy,
    OpenSearchAuthMethod,
    QueryHistoryType,
)
from onyx.utils.logger import setup_logger
from shared_configs.configs import MULTI_TENANT

logger = setup_logger()


def _int_env(name: str, default: int) -> int | None:
    """Parse an int env var: ``default`` when unset, None when the value is
    not an integer. A bad value is logged and turns off what depends on it,
    so it does not stop the import of this module."""
    raw = os.environ.get(name)
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        logger.error("%s=%r is not an integer", name, raw)
        return None


def _non_negative_int_env(name: str, default: int) -> int:
    """Parse an int env var, falling back to ``default`` when unset or negative."""
    value = int(os.environ.get(name) or default)
    if value < 0:
        logger.warning("%s=%d is negative; falling back to %d", name, value, default)
        return default
    return value


APP_HOST = "0.0.0.0"  # noqa: S104 — server bind address; intentional default for containerized deployment
APP_PORT = 8080
APP_API_PREFIX = os.environ.get("API_PREFIX", "")

API_SERVER_PROTOCOL = os.environ.get("API_SERVER_PROTOCOL", "http")
API_SERVER_HOST = os.environ.get("API_SERVER_HOST", "127.0.0.1")
API_SERVER_URL_OVERRIDE_FOR_HTTP_REQUESTS = os.environ.get(
    "API_SERVER_URL_OVERRIDE_FOR_HTTP_REQUESTS"
)

SEND_USER_METADATA_TO_LLM_PROVIDER = (
    os.environ.get("SEND_USER_METADATA_TO_LLM_PROVIDER", "")
).lower() == "true"

BLURB_SIZE = 128

MAX_ALLOWED_UPLOAD_SIZE_MB = _non_negative_int_env("MAX_ALLOWED_UPLOAD_SIZE_MB", 250)

DEFAULT_USER_FILE_MAX_UPLOAD_SIZE_MB = _non_negative_int_env(
    "DEFAULT_USER_FILE_MAX_UPLOAD_SIZE_MB", 100
)
GENERATIVE_MODEL_ACCESS_CHECK_FREQ = int(
    os.environ.get("GENERATIVE_MODEL_ACCESS_CHECK_FREQ") or 86400
)

DISABLE_USER_KNOWLEDGE = os.environ.get("DISABLE_USER_KNOWLEDGE", "").lower() == "true"

DISABLE_VECTOR_DB = os.environ.get("DISABLE_VECTOR_DB", "").lower() == "true"

HIDE_ONYX_BRANDING = os.environ.get("HIDE_ONYX_BRANDING", "").lower() == "true"

FORCED_DOCUMENT_SET_NAMES: list[str] = [
    name.strip()
    for name in os.environ.get("FORCED_DOCUMENT_SET_NAMES", "").split(",")
    if name.strip()
]

CACHE_BACKEND = CacheBackendType(
    os.environ.get("CACHE_BACKEND", CacheBackendType.REDIS)
)

QUERY_EMBEDDING_CACHE_ENABLED = (
    os.environ.get("QUERY_EMBEDDING_CACHE_ENABLED", "true").lower() == "true"
)
QUERY_EMBEDDING_CACHE_TTL_S = int(os.environ.get("QUERY_EMBEDDING_CACHE_TTL_S", "900"))
if QUERY_EMBEDDING_CACHE_TTL_S <= 0:
    raise ValueError("QUERY_EMBEDDING_CACHE_TTL_S must be positive.")

SHOW_EXTRA_CONNECTORS = os.environ.get("SHOW_EXTRA_CONNECTORS", "").lower() == "true"

ONYX_QUERY_HISTORY_TYPE = QueryHistoryType(
    (os.environ.get("ONYX_QUERY_HISTORY_TYPE") or QueryHistoryType.NORMAL.value).lower()
)

HIDE_QUERY_HISTORY_FROM_ADMIN_PANEL = (
    os.environ.get("HIDE_QUERY_HISTORY_FROM_ADMIN_PANEL", "").lower() == "true"
)

#####
# Web Configs
#####
# WEB_DOMAIN is used to set the redirect_uri after login flows
# NOTE: if you are having problems accessing the Onyx web UI locally (especially
# on Windows, try  setting this to `http://127.0.0.1:3000` instead and see if that
# fixes it)
WEB_DOMAIN = os.environ.get("WEB_DOMAIN") or "http://localhost:3000"

POSTHOG_API_KEY = os.environ.get("POSTHOG_API_KEY")
POSTHOG_HOST = os.environ.get("POSTHOG_HOST") or "https://us.i.posthog.com"


PASSWORD_MIN_LENGTH = int(os.getenv("PASSWORD_MIN_LENGTH", 8))
PASSWORD_MAX_LENGTH = int(os.getenv("PASSWORD_MAX_LENGTH", 64))
PASSWORD_REQUIRE_UPPERCASE = (
    os.environ.get("PASSWORD_REQUIRE_UPPERCASE", "false").lower() == "true"
)
PASSWORD_REQUIRE_LOWERCASE = (
    os.environ.get("PASSWORD_REQUIRE_LOWERCASE", "false").lower() == "true"
)
PASSWORD_REQUIRE_DIGIT = (
    os.environ.get("PASSWORD_REQUIRE_DIGIT", "false").lower() == "true"
)
PASSWORD_REQUIRE_SPECIAL_CHAR = (
    os.environ.get("PASSWORD_REQUIRE_SPECIAL_CHAR", "false").lower() == "true"
)

ENCRYPTION_KEY_SECRET = os.environ.get("ENCRYPTION_KEY_SECRET") or ""
ENCRYPTION_KEYS_JSON = os.environ.get("ENCRYPTION_KEYS", "").strip()
ENCRYPTION_WRITE_KEY_ID = (os.environ.get("ENCRYPTION_WRITE_KEY_ID") or "").strip()

MASK_CREDENTIAL_PREFIX = (
    os.environ.get("MASK_CREDENTIAL_PREFIX", "True").lower() != "false"
)

AUTH_BACKEND = AuthBackend(os.environ.get("AUTH_BACKEND") or AuthBackend.REDIS.value)

SESSION_EXPIRE_TIME_SECONDS = int(
    os.environ.get("SESSION_EXPIRE_TIME_SECONDS")
    or os.environ.get("REDIS_AUTH_EXPIRE_TIME_SECONDS")
    or 86400 * 7
)

REQUEST_TIMEOUT_SECONDS = int(os.environ.get("REQUEST_TIMEOUT_SECONDS") or 60)

# set `VALID_EMAIL_DOMAINS` to a comma seperated list of domains in order to
# restrict access to Onyx to only users with emails from those domains.
# E.g. `VALID_EMAIL_DOMAINS=example.com,example.org` will restrict Onyx
# signups to users with either an @example.com or an @example.org email.
# NOTE: maintaining `VALID_EMAIL_DOMAIN` to keep backwards compatibility
_VALID_EMAIL_DOMAIN = os.environ.get("VALID_EMAIL_DOMAIN", "")
_VALID_EMAIL_DOMAINS_STR = (
    os.environ.get("VALID_EMAIL_DOMAINS", "") or _VALID_EMAIL_DOMAIN
)
VALID_EMAIL_DOMAINS = (
    [
        domain.strip().lower()
        for domain in _VALID_EMAIL_DOMAINS_STR.split(",")
        if domain.strip()
    ]
    if _VALID_EMAIL_DOMAINS_STR
    else []
)

DISPOSABLE_EMAIL_DOMAINS_URL = os.environ.get(
    "DISPOSABLE_EMAIL_DOMAINS_URL",
    "https://disposable.github.io/disposable-email-domains/domains.json",
)

FREE_MAIL_DOMAINS_URL = os.environ.get(
    "FREE_MAIL_DOMAINS_URL",
    "https://f.hubspotusercontent40.net/hubfs/2832391/Marketing/Lead-Capture/free-domains-2.csv",
)

# Captcha cookie TTL — how long a verified captcha token remains valid in
# the browser cookie before the user has to solve another challenge. Sized
# to comfortably cover one Google OAuth round-trip (typically <10s) while
# keeping the replay window tight. 120s also matches Google's own v3 token
# lifetime, so a paired-up cookie + token never outlive each other.
CAPTCHA_COOKIE_TTL_SECONDS = int(os.environ.get("CAPTCHA_COOKIE_TTL_SECONDS", "120"))

BILLING_CACHE_TTL_SECONDS = int(os.environ.get("BILLING_CACHE_TTL_SECONDS", "3600"))

OAUTH_CLIENT_ID = (
    os.environ.get("OAUTH_CLIENT_ID", os.environ.get("GOOGLE_OAUTH_CLIENT_ID")) or ""
)
OAUTH_CLIENT_SECRET = (
    os.environ.get("OAUTH_CLIENT_SECRET", os.environ.get("GOOGLE_OAUTH_CLIENT_SECRET"))
    or ""
)

OAUTH_ENABLED = bool(OAUTH_CLIENT_ID and OAUTH_CLIENT_SECRET)

GOOGLE_LOGIN_BASE_SCOPES = ["openid", "email", "profile"]

GOOGLE_OAUTH_SCOPE_OVERRIDE: list[str] | None = None
_GOOGLE_OAUTH_SCOPE_OVERRIDE = os.environ.get("GOOGLE_OAUTH_SCOPE_OVERRIDE")

if _GOOGLE_OAUTH_SCOPE_OVERRIDE:
    try:
        GOOGLE_OAUTH_SCOPE_OVERRIDE = [
            scope.strip() for scope in _GOOGLE_OAUTH_SCOPE_OVERRIDE.split(",")
        ]
    except Exception:
        logger.exception(
            "Error configuring Google OAuth login scopes: %s",
            _GOOGLE_OAUTH_SCOPE_OVERRIDE,
        )

OPENID_CONFIG_URL = os.environ.get("OPENID_CONFIG_URL") or ""

OIDC_SCOPE_OVERRIDE: list[str] | None = None
_OIDC_SCOPE_OVERRIDE = os.environ.get("OIDC_SCOPE_OVERRIDE")

if _OIDC_SCOPE_OVERRIDE:
    try:
        OIDC_SCOPE_OVERRIDE = [
            scope.strip() for scope in _OIDC_SCOPE_OVERRIDE.split(",")
        ]
    except Exception:
        pass

# Enables PKCE for OIDC login flow. Disabled by default to preserve
# backwards compatibility for existing OIDC deployments.
OIDC_PKCE_ENABLED = os.environ.get("OIDC_PKCE_ENABLED", "").lower() == "true"

# Opt-in: capture IdP claims at OAuth login and enrich the chat experience
# with the user's directory profile (country, department, job title, ...) —
# an "Organization Profile" block in the system prompt plus `{{user.<key>}}`
# placeholders in agent prompts. Off by default: it sends directory data to
# the configured LLM, which deployments must consciously opt into.
IDP_PROFILE_ENRICHMENT_ENABLED = (
    os.environ.get("IDP_PROFILE_ENRICHMENT_ENABLED", "").lower() == "true"
)


def parse_idp_claim_map(raw: str | None) -> dict[str, list[str]]:
    """Parse the IDP_PROFILE_CLAIM_MAP env value, warning on every ignored
    shape. A silently dropped map is invisible misconfiguration (placeholders
    just stay empty), so anything not a dict-of-lists gets a log line."""
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        logger.warning("IDP_PROFILE_CLAIM_MAP is not valid JSON, ignoring it")
        return {}
    if not isinstance(parsed, dict):
        logger.warning(
            "IDP_PROFILE_CLAIM_MAP must be a JSON object, got %s, ignoring it",
            type(parsed).__name__,
        )
        return {}
    claim_map: dict[str, list[str]] = {}
    for key, aliases in parsed.items():
        if not isinstance(aliases, list):
            logger.warning(
                "IDP_PROFILE_CLAIM_MAP entry %r must map to a list of claim "
                "names, got %s, dropping it",
                key,
                type(aliases).__name__,
            )
            continue
        claim_map[str(key)] = [str(alias) for alias in aliases]
    return claim_map


IDP_PROFILE_CLAIM_MAP: dict[str, list[str]] = parse_idp_claim_map(
    os.environ.get("IDP_PROFILE_CLAIM_MAP")
)

SAML_CONF_DIR = os.environ.get("SAML_CONF_DIR") or "/app/onyx/configs/saml_config"

# Native mobile (Expo / React Native) SSO bridge. The app completes OAuth in the
# system browser (reusing the existing registered IdP callback), then the backend
# returns a single-use, PKCE-bound one-time code over a custom-scheme deep link —
# never a token. The app swaps the code for the session token at
# /auth/mobile/sso/exchange.
MOBILE_SSO_CODE_PREFIX = "mobile_sso_code:"
# Lifetime of the one-time code; intentionally short — it only has to survive the
# system-browser -> app handoff plus the immediate exchange call. A non-positive
# TTL would make Redis reject the SET, breaking every exchange — fail fast at boot.
MOBILE_SSO_CODE_TTL_SECONDS = int(os.environ.get("MOBILE_SSO_CODE_TTL_SECONDS") or 60)
if MOBILE_SSO_CODE_TTL_SECONDS < 1:
    raise ValueError("MOBILE_SSO_CODE_TTL_SECONDS must be >= 1")
MAGIC_LINK_ENABLED = os.environ.get("MAGIC_LINK_ENABLED", "").lower() == "true"
MAGIC_LINK_TOKEN_PREFIX = "magic_link:"
MAGIC_LINK_TTL_SECONDS = 15 * 60
_DEFAULT_MOBILE_REDIRECT_URIS = frozenset({"onyx://auth/callback"})
_MOBILE_ALLOWED_REDIRECT_URIS_RAW = os.environ.get("MOBILE_ALLOWED_REDIRECT_URIS", "")
MOBILE_ALLOWED_REDIRECT_URIS: frozenset[str] = frozenset(
    uri.strip() for uri in _MOBILE_ALLOWED_REDIRECT_URIS_RAW.split(",") if uri.strip()
)
if not MOBILE_ALLOWED_REDIRECT_URIS:
    if _MOBILE_ALLOWED_REDIRECT_URIS_RAW.strip():
        logger.warning(
            "MOBILE_ALLOWED_REDIRECT_URIS=%r parsed to an empty set; "
            "falling back to default %s",
            _MOBILE_ALLOWED_REDIRECT_URIS_RAW,
            _DEFAULT_MOBILE_REDIRECT_URIS,
        )
    MOBILE_ALLOWED_REDIRECT_URIS = _DEFAULT_MOBILE_REDIRECT_URIS

JWT_PUBLIC_KEY_URL: str | None = os.getenv("JWT_PUBLIC_KEY_URL") or None
JWT_EXPECTED_AUDIENCE: str | None = os.getenv("JWT_EXPECTED_AUDIENCE") or None
JWT_EXPECTED_ISSUER: str | None = os.getenv("JWT_EXPECTED_ISSUER") or None

USER_AUTH_SECRET = os.environ.get("USER_AUTH_SECRET", "")

# Bearer token guarding the API server's /metrics endpoint. Auth is required by
# default: scrapers must present this token as `Authorization: Bearer <token>`
# (the standard Prometheus scrape format). If neither this nor
# DISABLE_METRICS_AUTH is set, /metrics is locked (returns 401) — set one or the
# other deliberately.
METRICS_AUTH_TOKEN = os.environ.get("METRICS_AUTH_TOKEN") or ""

DISABLE_METRICS_AUTH = os.environ.get("DISABLE_METRICS_AUTH", "").lower() == "true"

PROMETHEUS_MULTIPROC_DIR = os.environ.get("PROMETHEUS_MULTIPROC_DIR") or None

ENABLE_PUBLIC_DOCS = os.environ.get("ENABLE_PUBLIC_DOCS", "").lower() == "true"

# Duration (in seconds) for which the FastAPI Users JWT token remains valid in the user's browser.
# By default, this is set to match the Redis expiry time for consistency.
AUTH_COOKIE_EXPIRE_TIME_SECONDS = int(
    os.environ.get("AUTH_COOKIE_EXPIRE_TIME_SECONDS") or 86400 * 7
)

REQUIRE_EMAIL_VERIFICATION = (
    os.environ.get("REQUIRE_EMAIL_VERIFICATION", "").lower() == "true"
)
SMTP_SERVER = os.environ.get("SMTP_SERVER") or ""
SMTP_PORT = int(os.environ.get("SMTP_PORT") or "587")
SMTP_USER = os.environ.get("SMTP_USER") or ""
SMTP_PASS = os.environ.get("SMTP_PASS") or ""
SMTP_STARTTLS = os.environ.get("SMTP_STARTTLS", "true").lower() not in (
    "false",
    "0",
    "no",
)
EMAIL_FROM = os.environ.get("EMAIL_FROM") or SMTP_USER
EMAIL_ARCHIVE_BCC_ADDRESSES = tuple(
    email_address.strip()
    for email_address in os.environ.get("EMAIL_ARCHIVE_BCC_ADDRESSES", "").split(",")
    if email_address.strip()
)

SENDGRID_API_KEY = os.environ.get("SENDGRID_API_KEY") or ""
EMAIL_CONFIGURED = (bool(SMTP_SERVER) and bool(EMAIL_FROM)) or bool(SENDGRID_API_KEY)

TRACK_EXTERNAL_IDP_EXPIRY = (
    os.environ.get("TRACK_EXTERNAL_IDP_EXPIRY", "").lower() == "true"
)


DOCUMENT_INDEX_NAME = "danswer_index"

OPENSEARCH_HOST = os.environ.get("OPENSEARCH_HOST") or "localhost"
OPENSEARCH_REST_API_PORT = int(os.environ.get("OPENSEARCH_REST_API_PORT") or 9200)
# TODO(andrei): 60 seconds is too much, we're just setting a high default
# timeout for now to examine why queries are slow.
# NOTE: This timeout applies to all requests the client makes, including bulk
# indexing.
DEFAULT_OPENSEARCH_CLIENT_TIMEOUT_S = int(
    os.environ.get("DEFAULT_OPENSEARCH_CLIENT_TIMEOUT_S") or 60
)
# TODO(andrei): 50 seconds is too much, we're just setting a high default
# timeout for now to examine why queries are slow.
# NOTE: To get useful partial results, this value should be less than the client
# timeout above.
DEFAULT_OPENSEARCH_QUERY_TIMEOUT_S = int(
    os.environ.get("DEFAULT_OPENSEARCH_QUERY_TIMEOUT_S") or 50
)
OPENSEARCH_ADMIN_USERNAME = os.environ.get("OPENSEARCH_ADMIN_USERNAME", "admin")
OPENSEARCH_ADMIN_PASSWORD = os.environ.get(
    "OPENSEARCH_ADMIN_PASSWORD", "StrongPassword123!"
)
OPENSEARCH_USE_SSL = os.environ.get("OPENSEARCH_USE_SSL", "true").lower() == "true"
OPENSEARCH_VERIFY_CERTS = (
    os.environ.get("OPENSEARCH_VERIFY_CERTS", "").lower() == "true"
)
OPENSEARCH_CA_CERTS: str | None = os.environ.get("OPENSEARCH_CA_CERTS") or None
_ssl_cert_file: str | None = os.environ.get("SSL_CERT_FILE") or None
if OPENSEARCH_CA_CERTS is None and _ssl_cert_file and os.path.exists(_ssl_cert_file):
    OPENSEARCH_CA_CERTS = _ssl_cert_file
# Client certificate + key for mutual TLS (OpenSearch authenticating us). Both
# must be set together.
OPENSEARCH_CLIENT_CERT: str | None = os.environ.get("OPENSEARCH_CLIENT_CERT") or None
OPENSEARCH_CLIENT_KEY: str | None = os.environ.get("OPENSEARCH_CLIENT_KEY") or None

OPENSEARCH_AUTH_METHOD = OpenSearchAuthMethod(
    (
        os.environ.get("OPENSEARCH_AUTH_METHOD") or OpenSearchAuthMethod.BASIC.value
    ).lower()
)
OPENSEARCH_AWS_REGION: str | None = os.environ.get("OPENSEARCH_AWS_REGION") or None
OPENSEARCH_AWS_SERVICE = os.environ.get("OPENSEARCH_AWS_SERVICE") or "es"

if OPENSEARCH_VERIFY_CERTS and not OPENSEARCH_USE_SSL:
    logger.warning(
        "OPENSEARCH_VERIFY_CERTS=true has no effect when OPENSEARCH_USE_SSL is "
        "false (the connection is not encrypted)."
    )
if bool(OPENSEARCH_CLIENT_CERT) != bool(OPENSEARCH_CLIENT_KEY):
    raise ValueError(
        "OPENSEARCH_CLIENT_CERT and OPENSEARCH_CLIENT_KEY must both be set "
        "(mutual TLS needs a client certificate and its private key)."
    )
for _os_name, _os_path in (
    ("OPENSEARCH_CA_CERTS", OPENSEARCH_CA_CERTS),
    ("OPENSEARCH_CLIENT_CERT", OPENSEARCH_CLIENT_CERT),
    ("OPENSEARCH_CLIENT_KEY", OPENSEARCH_CLIENT_KEY),
):
    if _os_path and not os.path.exists(_os_path):
        raise ValueError(f"{_os_name}={_os_path!r} does not exist.")

if OPENSEARCH_AUTH_METHOD == OpenSearchAuthMethod.IAM and not OPENSEARCH_AWS_REGION:
    raise ValueError(
        "OPENSEARCH_AWS_REGION must be set when OPENSEARCH_AUTH_METHOD=iam "
        "(AWS SigV4 signing needs the domain's region)."
    )

USING_AWS_MANAGED_OPENSEARCH = (
    os.environ.get("USING_AWS_MANAGED_OPENSEARCH", "").lower() == "true"
)

if (
    OPENSEARCH_AUTH_METHOD == OpenSearchAuthMethod.IAM
    and not USING_AWS_MANAGED_OPENSEARCH
):
    raise ValueError(
        "OPENSEARCH_AUTH_METHOD=iam is only supported for "
        "AWS-managed instances of OpenSearch."
    )

OPENSEARCH_PROFILING_DISABLED = (
    os.environ.get("OPENSEARCH_PROFILING_DISABLED", "true").lower() == "true"
)
OPENSEARCH_MATCH_HIGHLIGHTS_DISABLED = (
    os.environ.get("OPENSEARCH_MATCH_HIGHLIGHTS_DISABLED", "true").lower() == "true"
)
OPENSEARCH_EXPLAIN_ENABLED = (
    os.environ.get("OPENSEARCH_EXPLAIN_ENABLED", "").lower() == "true"
)
OPENSEARCH_TEXT_ANALYZER = os.environ.get("OPENSEARCH_TEXT_ANALYZER") or "english"

VERIFY_CREATE_OPENSEARCH_INDEX_ON_INIT_MT = (
    os.environ.get("VERIFY_CREATE_OPENSEARCH_INDEX_ON_INIT_MT", "true").lower()
    == "true"
)
PIT_KEEP_ALIVE: str = os.environ.get("PIT_KEEP_ALIVE") or "5m"
OPENSEARCH_INDEX_NUM_SHARDS: int | None = (
    int(os.environ["OPENSEARCH_INDEX_NUM_SHARDS"])
    if os.environ.get("OPENSEARCH_INDEX_NUM_SHARDS", None) is not None
    else None
)
OPENSEARCH_INDEX_NUM_REPLICAS: int | None = (
    int(os.environ["OPENSEARCH_INDEX_NUM_REPLICAS"])
    if os.environ.get("OPENSEARCH_INDEX_NUM_REPLICAS", None) is not None
    else None
)
ONYX_SEARCH_UI_USES_OPENSEARCH_KEYWORD_SEARCH = (
    os.environ.get("ONYX_SEARCH_UI_USES_OPENSEARCH_KEYWORD_SEARCH", "").lower()
    == "true"
)

DOCUMENT_INDEX_NUM_ATTEMPTS_ON_STARTUP = int(
    os.environ.get("NUM_RETRIES_ON_STARTUP") or 10
)

LOCAL_EMBEDDING_MODEL_STARTUP_TIMEOUT = int(
    os.environ.get("LOCAL_EMBEDDING_MODEL_STARTUP_TIMEOUT") or 1800
)

INDEX_BATCH_SIZE = int(os.environ.get("INDEX_BATCH_SIZE") or 16)

# Below are intended to match the env variables names used by the official postgres docker image
# https://hub.docker.com/_/postgres
POSTGRES_USER = os.environ.get("POSTGRES_USER") or "postgres"
POSTGRES_PASSWORD = urllib.parse.quote_plus(
    os.environ.get("POSTGRES_PASSWORD") or "password"
)
POSTGRES_HOST = os.environ.get("POSTGRES_HOST") or "127.0.0.1"
POSTGRES_PORT = os.environ.get("POSTGRES_PORT") or "5432"
POSTGRES_DB = os.environ.get("POSTGRES_DB") or "postgres"
AWS_REGION_NAME = os.environ.get("AWS_REGION_NAME") or "us-east-2"

ONYX_DB_SHARDS_JSON = os.environ.get("ONYX_DB_SHARDS", "").strip()
ONYX_DB_DEFAULT_SHARD = os.environ.get("ONYX_DB_DEFAULT_SHARD") or "default"
# Shard that holds the shared `public` catalog tables (user_tenant_mapping etc.)
# and the tenant -> shard map itself. Must be resolvable without a lookup.
ONYX_DB_CATALOG_SHARD = os.environ.get("ONYX_DB_CATALOG_SHARD") or ONYX_DB_DEFAULT_SHARD
ONYX_DB_NEW_TENANT_SHARD = (
    os.environ.get("ONYX_DB_NEW_TENANT_SHARD") or ONYX_DB_DEFAULT_SHARD
)
ONYX_DB_SHARD_POOL_SIZE = (
    int(os.environ["ONYX_DB_SHARD_POOL_SIZE"])
    if os.environ.get("ONYX_DB_SHARD_POOL_SIZE")
    else None
)
ONYX_DB_SHARD_POOL_OVERFLOW = (
    int(os.environ["ONYX_DB_SHARD_POOL_OVERFLOW"])
    if os.environ.get("ONYX_DB_SHARD_POOL_OVERFLOW")
    else None
)

if ONYX_DB_SHARD_POOL_SIZE is not None and ONYX_DB_SHARD_POOL_SIZE < 1:
    raise ValueError(
        f"ONYX_DB_SHARD_POOL_SIZE must be at least 1, got {ONYX_DB_SHARD_POOL_SIZE}"
    )
if ONYX_DB_SHARD_POOL_OVERFLOW is not None and ONYX_DB_SHARD_POOL_OVERFLOW < 0:
    raise ValueError(
        f"ONYX_DB_SHARD_POOL_OVERFLOW must be zero or greater, got "
        f"{ONYX_DB_SHARD_POOL_OVERFLOW}"
    )

ONYX_DB_SHARD_OVERRIDES_JSON = os.environ.get("ONYX_DB_SHARD_OVERRIDES", "").strip()
ONYX_DB_SHARD_MAP_TTL_SECONDS = int(
    os.environ.get("ONYX_DB_SHARD_MAP_TTL_SECONDS") or 60
)
ONYX_DB_SHARD_MAP_VERSION_POLL_SECONDS = float(
    os.environ.get("ONYX_DB_SHARD_MAP_VERSION_POLL_SECONDS") or 5
)

if ONYX_DB_SHARD_MAP_TTL_SECONDS <= 0:
    raise ValueError(
        f"ONYX_DB_SHARD_MAP_TTL_SECONDS must be positive, got "
        f"{ONYX_DB_SHARD_MAP_TTL_SECONDS}"
    )
if (
    not math.isfinite(ONYX_DB_SHARD_MAP_VERSION_POLL_SECONDS)
    or ONYX_DB_SHARD_MAP_VERSION_POLL_SECONDS <= 0
):
    raise ValueError(
        f"ONYX_DB_SHARD_MAP_VERSION_POLL_SECONDS must be a positive finite number, "
        f"got {ONYX_DB_SHARD_MAP_VERSION_POLL_SECONDS}"
    )

POSTGRES_API_SERVER_POOL_SIZE = int(
    os.environ.get("POSTGRES_API_SERVER_POOL_SIZE") or 40
)
POSTGRES_API_SERVER_POOL_OVERFLOW = int(
    os.environ.get("POSTGRES_API_SERVER_POOL_OVERFLOW") or 10
)

POSTGRES_API_SERVER_READ_ONLY_POOL_SIZE = int(
    os.environ.get("POSTGRES_API_SERVER_READ_ONLY_POOL_SIZE") or 10
)
POSTGRES_API_SERVER_READ_ONLY_POOL_OVERFLOW = int(
    os.environ.get("POSTGRES_API_SERVER_READ_ONLY_POOL_OVERFLOW") or 5
)

POSTGRES_USE_NULL_POOL = os.environ.get("POSTGRES_USE_NULL_POOL", "").lower() == "true"

POSTGRES_POOL_PRE_PING = (
    os.environ.get("POSTGRES_POOL_PRE_PING", "true").lower() == "true"
)

POSTGRES_POOL_RECYCLE_DEFAULT = 60 * 20
try:
    POSTGRES_POOL_RECYCLE = int(
        os.environ.get("POSTGRES_POOL_RECYCLE", POSTGRES_POOL_RECYCLE_DEFAULT)
    )
except ValueError:
    POSTGRES_POOL_RECYCLE = POSTGRES_POOL_RECYCLE_DEFAULT

POSTGRES_TCP_KEEPALIVES = (
    os.environ.get("POSTGRES_TCP_KEEPALIVES", "true").lower() == "true"
)
POSTGRES_TCP_KEEPALIVES_IDLE = int(os.environ.get("POSTGRES_TCP_KEEPALIVES_IDLE") or 30)
POSTGRES_TCP_KEEPALIVES_INTERVAL = int(
    os.environ.get("POSTGRES_TCP_KEEPALIVES_INTERVAL") or 10
)
POSTGRES_TCP_KEEPALIVES_COUNT = int(
    os.environ.get("POSTGRES_TCP_KEEPALIVES_COUNT") or 5
)

USE_IAM_AUTH = os.getenv("USE_IAM_AUTH", "False").lower() == "true"

POSTGRES_SSLMODE: str | None = os.environ.get("POSTGRES_SSLMODE") or None
POSTGRES_SSLROOTCERT: str | None = os.environ.get("POSTGRES_SSLROOTCERT") or None
# Client certificate + key for mutual TLS (the server authenticating us). Both
# must be set together, and are only used when POSTGRES_SSLMODE negotiates SSL
# (require / verify-ca / verify-full).
POSTGRES_SSLCERT: str | None = os.environ.get("POSTGRES_SSLCERT") or None
POSTGRES_SSLKEY: str | None = os.environ.get("POSTGRES_SSLKEY") or None
POSTGRES_SSLKEY_PASSWORD: str | None = (
    os.environ.get("POSTGRES_SSLKEY_PASSWORD") or None
)

_VALID_POSTGRES_SSLMODES = frozenset(
    {"disable", "allow", "prefer", "require", "verify-ca", "verify-full"}
)
_CA_VERIFYING_SSLMODES = frozenset({"verify-ca", "verify-full"})
_SSL_NEGOTIATING_SSLMODES = frozenset({"require", "verify-ca", "verify-full"})
_POSTGRES_SSL_FILE_SETTINGS = (
    ("POSTGRES_SSLROOTCERT", POSTGRES_SSLROOTCERT),
    ("POSTGRES_SSLCERT", POSTGRES_SSLCERT),
    ("POSTGRES_SSLKEY", POSTGRES_SSLKEY),
)
_HAS_POSTGRES_SSL_SECONDARY = any(
    [POSTGRES_SSLROOTCERT, POSTGRES_SSLCERT, POSTGRES_SSLKEY, POSTGRES_SSLKEY_PASSWORD]
)

if USE_IAM_AUTH:
    if POSTGRES_SSLMODE or _HAS_POSTGRES_SSL_SECONDARY:
        logger.warning(
            "USE_IAM_AUTH is enabled; ignoring POSTGRES_SSLMODE / POSTGRES_SSL* "
            "(IAM auth manages the database TLS connection)."
        )
elif POSTGRES_SSLMODE:
    if POSTGRES_SSLMODE not in _VALID_POSTGRES_SSLMODES:
        raise ValueError(
            f"Invalid POSTGRES_SSLMODE={POSTGRES_SSLMODE!r}. "
            f"Must be one of: {sorted(_VALID_POSTGRES_SSLMODES)}"
        )
    if POSTGRES_SSLMODE in _CA_VERIFYING_SSLMODES and not POSTGRES_SSLROOTCERT:
        raise ValueError(
            f"POSTGRES_SSLMODE={POSTGRES_SSLMODE!r} verifies the server "
            "certificate and requires POSTGRES_SSLROOTCERT (path to the CA "
            "bundle). Set it to your provider's CA, or to the system CA bundle "
            "if the server uses a publicly-trusted certificate."
        )
    if POSTGRES_SSLMODE == "require" and POSTGRES_SSLROOTCERT:
        logger.warning(
            "POSTGRES_SSLROOTCERT is set but POSTGRES_SSLMODE=require does not "
            "verify the server certificate; use verify-ca or verify-full to "
            "verify against the CA bundle."
        )
    # Mutual TLS: client cert + key must be provided together, under a mode that
    # actually negotiates SSL.
    if bool(POSTGRES_SSLCERT) != bool(POSTGRES_SSLKEY):
        raise ValueError(
            "POSTGRES_SSLCERT and POSTGRES_SSLKEY must both be set (mutual TLS "
            "needs a client certificate and its private key)."
        )
    if POSTGRES_SSLKEY_PASSWORD and not POSTGRES_SSLCERT:
        raise ValueError(
            "POSTGRES_SSLKEY_PASSWORD is set without a client certificate; it "
            "only decrypts POSTGRES_SSLKEY. Set POSTGRES_SSLCERT/POSTGRES_SSLKEY "
            "or unset the password."
        )
    if POSTGRES_SSLCERT and POSTGRES_SSLMODE not in _SSL_NEGOTIATING_SSLMODES:
        raise ValueError(
            f"POSTGRES_SSLCERT / POSTGRES_SSLKEY require POSTGRES_SSLMODE to be "
            f"one of {sorted(_SSL_NEGOTIATING_SSLMODES)} so TLS is negotiated; "
            f"got {POSTGRES_SSLMODE!r}."
        )
    for _name, _path in _POSTGRES_SSL_FILE_SETTINGS:
        if _path and not os.path.exists(_path):
            raise ValueError(f"{_name}={_path!r} does not exist.")
elif _HAS_POSTGRES_SSL_SECONDARY:
    raise ValueError(
        "POSTGRES_SSLROOTCERT / POSTGRES_SSLCERT / POSTGRES_SSLKEY / "
        "POSTGRES_SSLKEY_PASSWORD are set but POSTGRES_SSLMODE is not. Set a "
        "POSTGRES_SSLMODE (e.g. verify-full) so TLS is actually negotiated."
    )

USE_REDIS_IAM_AUTH = os.getenv("USE_REDIS_IAM_AUTH", "False").lower() == "true"
REDIS_SSL = os.getenv("REDIS_SSL", "").lower() == "true"
REDIS_HOST = os.environ.get("REDIS_HOST") or "localhost"
REDIS_PORT = int(os.environ.get("REDIS_PORT", 6379))
REDIS_PASSWORD = os.environ.get("REDIS_PASSWORD") or ""

REDIS_REPLICA_HOST = os.environ.get("REDIS_REPLICA_HOST") or REDIS_HOST

_REDIS_SENTINEL_HOSTS_STR = os.environ.get("REDIS_SENTINEL_HOSTS", "").strip()


def _parse_sentinel_hosts(raw: str) -> list[tuple[str, int]]:
    hosts: list[tuple[str, int]] = []
    for entry in (h.strip() for h in raw.split(",") if h.strip()):
        host, sep, port = entry.rpartition(":")
        if not sep or not host or not port.isdigit():
            raise ValueError(
                f"Invalid REDIS_SENTINEL_HOSTS entry {entry!r}; expected host:port."
            )
        port_num = int(port)
        if not 1 <= port_num <= 65535:
            raise ValueError(
                f"Invalid REDIS_SENTINEL_HOSTS port {port!r}; must be 1-65535."
            )
        hosts.append((host, port_num))
    return hosts


REDIS_SENTINEL_HOSTS: list[tuple[str, int]] = _parse_sentinel_hosts(
    _REDIS_SENTINEL_HOSTS_STR
)
REDIS_SENTINEL_MASTER_NAME = os.environ.get(
    "REDIS_SENTINEL_MASTER_NAME", "mymaster"
).strip()
REDIS_SENTINEL_PASSWORD = os.environ.get("REDIS_SENTINEL_PASSWORD") or None

if _REDIS_SENTINEL_HOSTS_STR and not REDIS_SENTINEL_HOSTS:
    raise ValueError(
        "REDIS_SENTINEL_HOSTS is set but no valid host:port pairs were parsed."
    )
if REDIS_SENTINEL_HOSTS and not REDIS_SENTINEL_MASTER_NAME:
    raise ValueError(
        "REDIS_SENTINEL_HOSTS is set but REDIS_SENTINEL_MASTER_NAME is empty."
    )
if REDIS_SENTINEL_HOSTS and USE_REDIS_IAM_AUTH:
    raise ValueError(
        "REDIS_SENTINEL_HOSTS and USE_REDIS_IAM_AUTH cannot be combined: Sentinel "
        "is for self-managed HA Redis, while IAM auth targets AWS ElastiCache "
        "(which manages failover itself)."
    )

REDIS_AUTH_KEY_PREFIX = "fastapi_users_token:"
REDIS_USER_SESSIONS_KEY_PREFIX = "fastapi_users_user_sessions:"

RATE_LIMIT_WINDOW_SECONDS: int | None = None
_rate_limit_window_seconds_str = os.environ.get("RATE_LIMIT_WINDOW_SECONDS")
if _rate_limit_window_seconds_str is not None:
    try:
        RATE_LIMIT_WINDOW_SECONDS = int(_rate_limit_window_seconds_str)
    except ValueError:
        pass

RATE_LIMIT_MAX_REQUESTS: int | None = None
_rate_limit_max_requests_str = os.environ.get("RATE_LIMIT_MAX_REQUESTS")
if _rate_limit_max_requests_str is not None:
    try:
        RATE_LIMIT_MAX_REQUESTS = int(_rate_limit_max_requests_str)
    except ValueError:
        pass

AUTH_RATE_LIMITING_ENABLED = RATE_LIMIT_MAX_REQUESTS and RATE_LIMIT_WINDOW_SECONDS

FEEDBACK_RATE_LIMIT_MAX_REQUESTS = int(
    os.environ.get("FEEDBACK_RATE_LIMIT_MAX_REQUESTS", "100")
)
FEEDBACK_RATE_LIMIT_WINDOW_SECONDS = int(
    os.environ.get("FEEDBACK_RATE_LIMIT_WINDOW_SECONDS", "60")
)
FEEDBACK_RATE_LIMITING_ENABLED = (
    FEEDBACK_RATE_LIMIT_MAX_REQUESTS > 0
    and FEEDBACK_RATE_LIMIT_WINDOW_SECONDS > 0
    and CACHE_BACKEND == CacheBackendType.REDIS
)

REDIS_DB_NUMBER = int(os.environ.get("REDIS_DB_NUMBER", 0))

REDIS_DB_NUMBER_CELERY_RESULT_BACKEND = int(
    os.environ.get("REDIS_DB_NUMBER_CELERY_RESULT_BACKEND", 14)
)
REDIS_DB_NUMBER_CELERY = int(os.environ.get("REDIS_DB_NUMBER_CELERY", 15))

REDIS_HEALTH_CHECK_INTERVAL = int(os.environ.get("REDIS_HEALTH_CHECK_INTERVAL", 60))

REDIS_POOL_MAX_CONNECTIONS = int(os.environ.get("REDIS_POOL_MAX_CONNECTIONS", 128))

REDIS_SOCKET_CONNECT_TIMEOUT = float(
    os.environ.get("REDIS_SOCKET_CONNECT_TIMEOUT") or 10
)
REDIS_SOCKET_TIMEOUT = float(os.environ.get("REDIS_SOCKET_TIMEOUT") or 30)
REDIS_SOCKET_TIMEOUT_KWARGS: dict[str, float] = {
    "socket_connect_timeout": REDIS_SOCKET_CONNECT_TIMEOUT,
    "socket_timeout": REDIS_SOCKET_TIMEOUT,
}

# https://docs.celeryq.dev/en/stable/userguide/configuration.html#redis-backend-settings
# should be one of "required", "optional", or "none"
REDIS_SSL_CERT_REQS = os.getenv("REDIS_SSL_CERT_REQS", "none")
REDIS_SSL_CA_CERTS = os.getenv("REDIS_SSL_CA_CERTS", None)
REDIS_SSL_CHECK_HOSTNAME = (
    os.getenv("REDIS_SSL_CHECK_HOSTNAME", "false").lower() == "true"
)
# Client certificate + key for Redis mutual TLS (the server authenticating us).
# Both must be set together and require REDIS_SSL=true. A managed Redis may hand
# these out base64-encoded — decode them to files (e.g. a mounted secret) and
# point these at the paths.
REDIS_SSL_CERTFILE: str | None = os.getenv("REDIS_SSL_CERTFILE") or None
REDIS_SSL_KEYFILE: str | None = os.getenv("REDIS_SSL_KEYFILE") or None

if bool(REDIS_SSL_CERTFILE) != bool(REDIS_SSL_KEYFILE):
    raise ValueError(
        "REDIS_SSL_CERTFILE and REDIS_SSL_KEYFILE must both be set (mutual TLS "
        "needs a client certificate and its private key)."
    )
if (REDIS_SSL_CERTFILE or REDIS_SSL_KEYFILE) and not REDIS_SSL:
    raise ValueError(
        "REDIS_SSL_CERTFILE / REDIS_SSL_KEYFILE require REDIS_SSL=true so a TLS "
        "connection is negotiated."
    )
for _redis_tls_name, _redis_tls_path in (
    ("REDIS_SSL_CERTFILE", REDIS_SSL_CERTFILE),
    ("REDIS_SSL_KEYFILE", REDIS_SSL_KEYFILE),
):
    if _redis_tls_path and not os.path.exists(_redis_tls_path):
        raise ValueError(f"{_redis_tls_name}={_redis_tls_path!r} does not exist.")

CELERY_RESULT_EXPIRES = int(os.environ.get("CELERY_RESULT_EXPIRES", 86400))

PRUNE_FAILURE_BACKOFF_SECONDS = int(
    os.environ.get("PRUNE_FAILURE_BACKOFF_SECONDS") or 30 * 60
)

# https://docs.celeryq.dev/en/stable/userguide/configuration.html#broker-pool-limit
# Setting to None may help when there is a proxy in the way closing idle connections
_CELERY_BROKER_POOL_LIMIT_DEFAULT = 10
try:
    CELERY_BROKER_POOL_LIMIT = int(
        os.environ.get("CELERY_BROKER_POOL_LIMIT", _CELERY_BROKER_POOL_LIMIT_DEFAULT)
    )
except ValueError:
    CELERY_BROKER_POOL_LIMIT = _CELERY_BROKER_POOL_LIMIT_DEFAULT

_CELERY_WORKER_LIGHT_CONCURRENCY_DEFAULT = 24
try:
    CELERY_WORKER_LIGHT_CONCURRENCY = int(
        os.environ.get(
            "CELERY_WORKER_LIGHT_CONCURRENCY",
            _CELERY_WORKER_LIGHT_CONCURRENCY_DEFAULT,
        )
    )
except ValueError:
    CELERY_WORKER_LIGHT_CONCURRENCY = _CELERY_WORKER_LIGHT_CONCURRENCY_DEFAULT

_CELERY_WORKER_LIGHT_PREFETCH_MULTIPLIER_DEFAULT = 8
try:
    CELERY_WORKER_LIGHT_PREFETCH_MULTIPLIER = int(
        os.environ.get(
            "CELERY_WORKER_LIGHT_PREFETCH_MULTIPLIER",
            _CELERY_WORKER_LIGHT_PREFETCH_MULTIPLIER_DEFAULT,
        )
    )
except ValueError:
    CELERY_WORKER_LIGHT_PREFETCH_MULTIPLIER = (
        _CELERY_WORKER_LIGHT_PREFETCH_MULTIPLIER_DEFAULT
    )

_CELERY_WORKER_DOCPROCESSING_CONCURRENCY_DEFAULT = 6
try:
    env_value = os.environ.get("CELERY_WORKER_DOCPROCESSING_CONCURRENCY")
    if not env_value:
        env_value = os.environ.get("NUM_INDEXING_WORKERS")

    if not env_value:
        env_value = str(_CELERY_WORKER_DOCPROCESSING_CONCURRENCY_DEFAULT)
    CELERY_WORKER_DOCPROCESSING_CONCURRENCY = int(env_value)
except ValueError:
    CELERY_WORKER_DOCPROCESSING_CONCURRENCY = (
        _CELERY_WORKER_DOCPROCESSING_CONCURRENCY_DEFAULT
    )

MAX_CONCURRENT_PORT_ATTEMPTS = max(
    1, _non_negative_int_env("MAX_CONCURRENT_PORT_ATTEMPTS", 2)
)

MAX_CONCURRENT_USER_FILE_PORT_ATTEMPTS = max(
    1, _non_negative_int_env("MAX_CONCURRENT_USER_FILE_PORT_ATTEMPTS", 1)
)

MAX_CONSECUTIVE_PORT_FAILURES_BEFORE_PAUSE = max(
    1, _non_negative_int_env("MAX_CONSECUTIVE_PORT_FAILURES_BEFORE_PAUSE", 5)
)

PORT_SWAP_VERIFY_DOCS_PER_UNIT = _non_negative_int_env(
    "PORT_SWAP_VERIFY_DOCS_PER_UNIT", 3
)
PORT_SWAP_VERIFY_RETRY_DELAY_S = _non_negative_int_env(
    "PORT_SWAP_VERIFY_RETRY_DELAY_S", 300
)
_pre_swap_warmup_max_queries = _int_env("PRE_SWAP_WARMUP_MAX_QUERIES", 500)
_pre_swap_warmup_max_seconds = _int_env("PRE_SWAP_WARMUP_MAX_SECONDS", 900)
_pre_swap_warmup_target_ms = _int_env("PRE_SWAP_WARMUP_TARGET_MS", 500)
PRE_SWAP_WARMUP_MAX_QUERIES = (
    0
    if _pre_swap_warmup_max_queries is None
    or _pre_swap_warmup_max_seconds is None
    or _pre_swap_warmup_target_ms is None
    else max(0, _pre_swap_warmup_max_queries)
)
PRE_SWAP_WARMUP_MAX_SECONDS = max(0, _pre_swap_warmup_max_seconds or 0)
PRE_SWAP_WARMUP_TARGET_MS = max(0, _pre_swap_warmup_target_ms or 0)

OLD_INDEX_RECLAIM_ENABLED = (
    os.environ.get("OLD_INDEX_RECLAIM_ENABLED", "true").lower() == "true"
)
OLD_INDEX_RETENTION_HOURS = _non_negative_int_env("OLD_INDEX_RETENTION_HOURS", 24)
OLD_INDEX_RECLAIM_MAX_PER_RUN = max(
    1, _non_negative_int_env("OLD_INDEX_RECLAIM_MAX_PER_RUN", 5)
)
OLD_INDEX_RECLAIM_MAX_ATTEMPTS = max(
    1, _non_negative_int_env("OLD_INDEX_RECLAIM_MAX_ATTEMPTS", 5)
)
OLD_INDEX_RECLAIM_DELETE_BATCH_SIZE = max(
    1, _non_negative_int_env("OLD_INDEX_RECLAIM_DELETE_BATCH_SIZE", 10_000)
)

_CELERY_WORKER_DOCFETCHING_CONCURRENCY_DEFAULT = 1
try:
    env_value = os.environ.get("CELERY_WORKER_DOCFETCHING_CONCURRENCY")
    if not env_value:
        env_value = os.environ.get("NUM_DOCFETCHING_WORKERS")

    if not env_value:
        env_value = str(_CELERY_WORKER_DOCFETCHING_CONCURRENCY_DEFAULT)
    CELERY_WORKER_DOCFETCHING_CONCURRENCY = int(env_value)
except ValueError:
    CELERY_WORKER_DOCFETCHING_CONCURRENCY = (
        _CELERY_WORKER_DOCFETCHING_CONCURRENCY_DEFAULT
    )

_docconversion_concurrency = _int_env("CELERY_WORKER_DOCCONVERSION_CONCURRENCY", 2)
CELERY_WORKER_DOCCONVERSION_CONCURRENCY = max(
    1, 2 if _docconversion_concurrency is None else _docconversion_concurrency
)
_docconversion_window_batches = _int_env("DOCCONVERSION_WINDOW_BATCHES", 32)
DOCCONVERSION_WINDOW_BATCHES = max(
    1, 32 if _docconversion_window_batches is None else _docconversion_window_batches
)

_docconversion_stall_seconds = _int_env("DOCCONVERSION_STALL_SECONDS", 300)
DOCCONVERSION_STALL_SECONDS = max(
    1, 300 if _docconversion_stall_seconds is None else _docconversion_stall_seconds
)

CELERY_WORKER_PRIMARY_CONCURRENCY = int(
    os.environ.get("CELERY_WORKER_PRIMARY_CONCURRENCY") or 4
)

CELERY_WORKER_PRIMARY_POOL_OVERFLOW = int(
    os.environ.get("CELERY_WORKER_PRIMARY_POOL_OVERFLOW") or 4
)

CELERY_WORKER_HEAVY_CONCURRENCY = int(
    os.environ.get("CELERY_WORKER_HEAVY_CONCURRENCY") or 4
)

CELERY_WORKER_MONITORING_CONCURRENCY = int(
    os.environ.get("CELERY_WORKER_MONITORING_CONCURRENCY") or 1
)

CELERY_WORKER_USER_FILE_PROCESSING_CONCURRENCY = int(
    os.environ.get("CELERY_WORKER_USER_FILE_PROCESSING_CONCURRENCY") or 2
)

CELERY_WORKER_SCHEDULED_TASKS_CONCURRENCY = int(
    os.environ.get("CELERY_WORKER_SCHEDULED_TASKS_CONCURRENCY") or 32
)

SCHEDULED_TASK_FIRE_WINDOW_SECONDS = max(
    0, int(os.environ.get("SCHEDULED_TASK_FIRE_WINDOW_SECONDS") or 300)
)

DOCUMENT_INDEX_SYNC_MAX_TASKS = 8192

DOCUMENT_CLEANUP_BATCH_SIZE = int(os.environ.get("DOCUMENT_CLEANUP_BATCH_SIZE") or 500)

DB_YIELD_PER_DEFAULT = 64

POLL_CONNECTOR_OFFSET = 30  # Minutes overlap between poll windows

# View the list here:
# https://github.com/onyx-dot-app/onyx/blob/main/backend/onyx/connectors/factory.py
# If this is empty, all connectors are enabled, this is an option for security heavy orgs where
# only very select connectors are enabled and admins cannot add other connector types
ENABLED_CONNECTOR_TYPES = os.environ.get("ENABLED_CONNECTOR_TYPES") or ""

ENABLE_EXPENSIVE_EXPERT_CALLS = False


WEB_CONNECTOR_IGNORED_CLASSES = os.environ.get(
    "WEB_CONNECTOR_IGNORED_CLASSES", "sidebar,footer"
).split(",")
WEB_CONNECTOR_IGNORED_ELEMENTS = os.environ.get(
    "WEB_CONNECTOR_IGNORED_ELEMENTS", "nav,footer,meta,script,style,symbol,aside"
).split(",")
WEB_CONNECTOR_OAUTH_CLIENT_ID = os.environ.get("WEB_CONNECTOR_OAUTH_CLIENT_ID")
WEB_CONNECTOR_OAUTH_CLIENT_SECRET = os.environ.get("WEB_CONNECTOR_OAUTH_CLIENT_SECRET")
WEB_CONNECTOR_OAUTH_TOKEN_URL = os.environ.get("WEB_CONNECTOR_OAUTH_TOKEN_URL")

OPEN_URL_PLAYWRIGHT_FALLBACK_ENABLED = (
    os.environ.get("OPEN_URL_PLAYWRIGHT_FALLBACK_ENABLED", "true").lower() == "true"
)
# The fallback browser runs inside the calling process. Onyx kills a browser when
# its render passes the time limit, or when all fallback browsers in the process
# together pass the memory limit (the largest goes). 0 turns off the memory limit.
OPEN_URL_PLAYWRIGHT_TIMEOUT_SECONDS = max(
    1, _non_negative_int_env("OPEN_URL_PLAYWRIGHT_TIMEOUT_SECONDS", 60)
)
OPEN_URL_PLAYWRIGHT_MAX_MEMORY_MB = _non_negative_int_env(
    "OPEN_URL_PLAYWRIGHT_MAX_MEMORY_MB", 2048
)
OPEN_URL_PLAYWRIGHT_MAX_CONCURRENCY = max(
    1, _non_negative_int_env("OPEN_URL_PLAYWRIGHT_MAX_CONCURRENCY", 3)
)

OPEN_URL_MAX_HTML_SIZE_BYTES = int(
    os.environ.get("OPEN_URL_MAX_HTML_SIZE_BYTES") or 20 * 1024 * 1024
)
OPEN_URL_MAX_PDF_SIZE_BYTES = int(
    os.environ.get("OPEN_URL_MAX_PDF_SIZE_BYTES") or 50 * 1024 * 1024
)
OPEN_URL_BODY_DEADLINE_SECONDS = float(
    os.environ.get("OPEN_URL_BODY_DEADLINE_SECONDS") or 120
)
OPEN_URLS_MAX_URLS_PER_REQUEST = int(
    os.environ.get("OPEN_URLS_MAX_URLS_PER_REQUEST") or 20
)


# Whether the open_url tool enforces SSRF protection (rejecting URLs that
# resolve to private/internal IPs). Default true to keep multi-tenant SaaS
# safe. Self-hosted operators on trusted networks (e.g. internal docs that
# resolve to RFC1918 addresses via split-horizon DNS) can set to false to
# allow fetching from private ranges.
OPEN_URL_VALIDATE_SSRF = (
    os.environ.get("OPEN_URL_VALIDATE_SSRF", "true").lower() == "true"
)

MCP_SERVER_ALLOW_PRIVATE_NETWORK = (
    os.environ.get("MCP_SERVER_ALLOW_PRIVATE_NETWORK", "false").lower() == "true"
)

MCP_SERVER_ALLOW_LOOPBACK = (
    os.environ.get("MCP_SERVER_ALLOW_LOOPBACK", "false").lower() == "true"
)

HTML_BASED_CONNECTOR_TRANSFORM_LINKS_STRATEGY = os.environ.get(
    "HTML_BASED_CONNECTOR_TRANSFORM_LINKS_STRATEGY",
    HtmlBasedConnectorTransformLinksStrategy.STRIP,
)

NOTION_CONNECTOR_DISABLE_RECURSIVE_PAGE_LOOKUP = (
    os.environ.get("NOTION_CONNECTOR_DISABLE_RECURSIVE_PAGE_LOOKUP", "").lower()
    == "true"
)


CONFLUENCE_CONNECTOR_LABELS_TO_SKIP = [
    ignored_tag
    for ignored_tag in os.environ.get("CONFLUENCE_CONNECTOR_LABELS_TO_SKIP", "").split(
        ","
    )
    if ignored_tag
]

CONFLUENCE_CONNECTOR_ATTACHMENT_SIZE_THRESHOLD = int(
    os.environ.get("CONFLUENCE_CONNECTOR_ATTACHMENT_SIZE_THRESHOLD", 10 * 1024 * 1024)
)
CONFLUENCE_CONNECTOR_ATTACHMENT_CHAR_COUNT_THRESHOLD = int(
    os.environ.get("CONFLUENCE_CONNECTOR_ATTACHMENT_CHAR_COUNT_THRESHOLD", 200_000)
)

_RAW_CONFLUENCE_CONNECTOR_USER_PROFILES_OVERRIDE = os.environ.get(
    "CONFLUENCE_CONNECTOR_USER_PROFILES_OVERRIDE", ""
)
CONFLUENCE_CONNECTOR_USER_PROFILES_OVERRIDE = cast(
    list[dict[str, str]] | None,
    (
        json.loads(_RAW_CONFLUENCE_CONNECTOR_USER_PROFILES_OVERRIDE)
        if _RAW_CONFLUENCE_CONNECTOR_USER_PROFILES_OVERRIDE
        else None
    ),
)

# Due to breakages in the confluence API, the timezone offset must be specified client side
# to match the user's specified timezone.

# The current state of affairs:
# CQL queries are parsed in the user's timezone and cannot be specified in UTC
# no API retrieves the user's timezone
# All data is returned in UTC, so we can't derive the user's timezone from that

# https://community.developer.atlassian.com/t/confluence-cloud-time-zone-get-via-rest-api/35954/16
# https://jira.atlassian.com/browse/CONFCLOUD-69670


def get_current_tz_offset() -> int:
    offset = datetime.now(timezone.utc).astimezone().utcoffset()
    return round(offset.total_seconds() / 3600) if offset is not None else 0


# enter as a floating point offset from UTC in hours (-24 < val < 24)
# this will be applied globally, so it probably makes sense to transition this to per
# connector as some point.
# For the default value, we assume that the user's local timezone is more likely to be
# correct (i.e. the configured user's timezone or the default server one) than UTC.
# https://developer.atlassian.com/cloud/confluence/cql-fields/#created
CONFLUENCE_TIMEZONE_OFFSET = float(
    os.environ.get("CONFLUENCE_TIMEZONE_OFFSET", get_current_tz_offset())
)

CONFLUENCE_USE_ONYX_USERS_FOR_GROUP_SYNC = (
    os.environ.get("CONFLUENCE_USE_ONYX_USERS_FOR_GROUP_SYNC", "").lower() == "true"
)

GOOGLE_DRIVE_CONNECTOR_SIZE_THRESHOLD = int(
    os.environ.get("GOOGLE_DRIVE_CONNECTOR_SIZE_THRESHOLD", 10 * 1024 * 1024)
)

_GOOGLE_DRIVE_CONVERSION_WORKERS_DEFAULT = 32
try:
    GOOGLE_DRIVE_CONVERSION_WORKERS = max(
        1,
        int(
            os.environ.get("GOOGLE_DRIVE_CONVERSION_WORKERS")
            or _GOOGLE_DRIVE_CONVERSION_WORKERS_DEFAULT
        ),
    )
except ValueError:
    logger.warning(
        "GOOGLE_DRIVE_CONVERSION_WORKERS=%r is not an integer; falling back to %d",
        os.environ.get("GOOGLE_DRIVE_CONVERSION_WORKERS"),
        _GOOGLE_DRIVE_CONVERSION_WORKERS_DEFAULT,
    )
    GOOGLE_DRIVE_CONVERSION_WORKERS = _GOOGLE_DRIVE_CONVERSION_WORKERS_DEFAULT

SHAREPOINT_CONVERSION_WORKERS = max(
    1, _int_env("SHAREPOINT_CONVERSION_WORKERS", 4) or 4
)

SHAREPOINT_LISTING_WORKERS = max(1, _int_env("SHAREPOINT_LISTING_WORKERS", 8) or 8)

GOOGLE_DRIVE_ADVANCED_PARSE_MAX_BYTES = int(
    os.environ.get("GOOGLE_DRIVE_ADVANCED_PARSE_MAX_BYTES") or 50 * 1024 * 1024
)

GOOGLE_DRIVE_QUOTA_MODEL = (
    os.environ.get("GOOGLE_DRIVE_QUOTA_MODEL") or "units"
).lower()
_drive_quota_per_project = _int_env(
    "GOOGLE_DRIVE_QUOTA_PER_PROJECT",
    12_000 if GOOGLE_DRIVE_QUOTA_MODEL == "requests" else 1_000_000,
)
_drive_quota_per_user = _int_env(
    "GOOGLE_DRIVE_QUOTA_PER_USER",
    12_000 if GOOGLE_DRIVE_QUOTA_MODEL == "requests" else 325_000,
)
_docs_reads_per_project = _int_env("GOOGLE_DOCS_READS_PER_PROJECT", 3_000)
_docs_reads_per_user = _int_env("GOOGLE_DOCS_READS_PER_USER", 300)
_limiter_budgets_valid = None not in (
    _drive_quota_per_project,
    _drive_quota_per_user,
    _docs_reads_per_project,
    _docs_reads_per_user,
)
GOOGLE_DRIVE_QUOTA_PER_PROJECT = _drive_quota_per_project or 0
GOOGLE_DRIVE_QUOTA_PER_USER = _drive_quota_per_user or 0
GOOGLE_DOCS_READS_PER_PROJECT = _docs_reads_per_project or 0
GOOGLE_DOCS_READS_PER_USER = _docs_reads_per_user or 0

SOURCE_API_LIMITER_ENABLED = _limiter_budgets_valid

CONNECTOR_MAX_EXTRACTED_TEXT_CHARS = int(
    os.environ.get("CONNECTOR_MAX_EXTRACTED_TEXT_CHARS") or 10_000_000
)

DRUPAL_WIKI_ATTACHMENT_SIZE_THRESHOLD = int(
    os.environ.get("DRUPAL_WIKI_ATTACHMENT_SIZE_THRESHOLD", 10 * 1024 * 1024)
)

SHAREPOINT_CONNECTOR_SIZE_THRESHOLD = int(
    os.environ.get("SHAREPOINT_CONNECTOR_SIZE_THRESHOLD", 20 * 1024 * 1024)
)

OUTLOOK_CONNECTOR_ATTACHMENT_SIZE_THRESHOLD = int(
    os.environ.get("OUTLOOK_CONNECTOR_ATTACHMENT_SIZE_THRESHOLD", 20 * 1024 * 1024)
)

TEAMS_CONNECTOR_ATTACHMENT_SIZE_THRESHOLD = int(
    os.environ.get("TEAMS_CONNECTOR_ATTACHMENT_SIZE_THRESHOLD", 20 * 1024 * 1024)
)

AIRTABLE_ATTACHMENT_SIZE_THRESHOLD = int(
    os.environ.get("AIRTABLE_ATTACHMENT_SIZE_THRESHOLD", 10 * 1024 * 1024)
)

BLOB_STORAGE_SIZE_THRESHOLD = int(
    os.environ.get("BLOB_STORAGE_SIZE_THRESHOLD", 20 * 1024 * 1024)
)

AZURE_DATALAKE_ACL_READ_CONCURRENCY = int(
    os.environ.get("AZURE_DATALAKE_ACL_READ_CONCURRENCY") or 16
)

BOX_CONNECTOR_SIZE_THRESHOLD = int(
    os.environ.get("BOX_CONNECTOR_SIZE_THRESHOLD", 20 * 1024 * 1024)
)

DROPBOX_CONNECTOR_SIZE_THRESHOLD = int(
    os.environ.get("DROPBOX_CONNECTOR_SIZE_THRESHOLD", 20 * 1024 * 1024)
)

JIRA_CONNECTOR_LABELS_TO_SKIP = [
    ignored_tag
    for ignored_tag in os.environ.get("JIRA_CONNECTOR_LABELS_TO_SKIP", "").split(",")
    if ignored_tag
]
JIRA_CONNECTOR_MAX_TICKET_SIZE = int(
    os.environ.get("JIRA_CONNECTOR_MAX_TICKET_SIZE", 100 * 1024)
)
JIRA_SLIM_PAGE_SIZE = int(os.environ.get("JIRA_SLIM_PAGE_SIZE", 500))

GONG_CONNECTOR_START_TIME = os.environ.get("GONG_CONNECTOR_START_TIME")

ZOOM_TRANSCRIPT_LAG_BUFFER_HOURS = max(
    0, int(os.environ.get("ZOOM_TRANSCRIPT_LAG_BUFFER_HOURS") or 72)
)

GITHUB_CONNECTOR_BASE_URL = os.environ.get("GITHUB_CONNECTOR_BASE_URL") or None

GITLAB_CONNECTOR_INCLUDE_CODE_FILES = (
    os.environ.get("GITLAB_CONNECTOR_INCLUDE_CODE_FILES", "").lower() == "true"
)

# Typically set to http://localhost:3000 for OAuth connector development
CONNECTOR_LOCALHOST_OVERRIDE = os.getenv("CONNECTOR_LOCALHOST_OVERRIDE")

EGNYTE_CLIENT_ID = os.getenv("EGNYTE_CLIENT_ID")
EGNYTE_CLIENT_SECRET = os.getenv("EGNYTE_CLIENT_SECRET")

LINEAR_CLIENT_ID = os.getenv("LINEAR_CLIENT_ID")
LINEAR_CLIENT_SECRET = os.getenv("LINEAR_CLIENT_SECRET")

SALESFORCE_CLIENT_ID = os.getenv("SALESFORCE_CLIENT_ID")
SALESFORCE_CLIENT_SECRET = os.getenv("SALESFORCE_CLIENT_SECRET")

SLACK_NUM_THREADS = int(os.getenv("SLACK_NUM_THREADS") or 8)
MAX_SLACK_QUERY_EXPANSIONS = int(os.environ.get("MAX_SLACK_QUERY_EXPANSIONS", "5"))

SLACK_THREAD_CONTEXT_BATCH_SIZE = int(
    os.environ.get("SLACK_THREAD_CONTEXT_BATCH_SIZE", "5")
)
MAX_SLACK_THREAD_CONTEXT_MESSAGES = int(
    os.environ.get("MAX_SLACK_THREAD_CONTEXT_MESSAGES", "5")
)

TESTRAIL_BASE_URL = os.environ.get("TESTRAIL_BASE_URL", "")
TESTRAIL_USERNAME = os.environ.get("TESTRAIL_USERNAME", "")
TESTRAIL_API_KEY = os.environ.get("TESTRAIL_API_KEY", "")

LEAVE_CONNECTOR_ACTIVE_ON_INITIALIZATION_FAILURE = (
    os.environ.get("LEAVE_CONNECTOR_ACTIVE_ON_INITIALIZATION_FAILURE", "").lower()
    == "true"
)

DEFAULT_PRUNING_FREQ = 60 * 60 * 24 * 7
DEFAULT_REFRESH_FREQ = 60 * 30

ALLOW_SIMULTANEOUS_PRUNING = (
    os.environ.get("ALLOW_SIMULTANEOUS_PRUNING", "").lower() == "true"
)

MAX_PRUNING_DOCUMENT_RETRIEVAL_PER_MINUTE = int(
    os.environ.get("MAX_PRUNING_DOCUMENT_RETRIEVAL_PER_MINUTE", 0)
)

ZENDESK_CONNECTOR_SKIP_ARTICLE_LABELS = os.environ.get(
    "ZENDESK_CONNECTOR_SKIP_ARTICLE_LABELS", ""
).split(",")


CONTINUE_ON_CONNECTOR_FAILURE = os.environ.get(
    "CONTINUE_ON_CONNECTOR_FAILURE", ""
).lower() not in ["false", ""]
# When true, indexing makes a best effort to keep going past errors that it
# can bound:
#   1. The >3-failures-AND->10%-ratio threshold abort is disabled, so a
#      connector that yields many per-doc/entity `ConnectorFailure`s no longer
#      aborts the attempt.
#   2. Unhandled exceptions inside docprocessing (per-batch) are converted into
#      `DocumentFailure`s for the docs in the batch (or an `EntityFailure` if
#      the batch couldn't be loaded). The batch is marked complete so the
#      attempt can resolve as COMPLETED_WITH_ERRORS.
# Does NOT swallow unhandled exceptions raised from the connector generator
# itself: those still mark the attempt FAILED, because we have no entity
# context to isolate the failing item and silently advancing would risk
# skipping source data. Operators must triage those by fixing the connector.
PERSISTENT_INDEXING = os.environ.get("PERSISTENT_INDEXING", "").lower() == "true"
DISABLE_INDEX_UPDATE_ON_SWAP = (
    os.environ.get("DISABLE_INDEX_UPDATE_ON_SWAP", "").lower() == "true"
)
ENABLE_MULTIPASS_INDEXING = (
    os.environ.get("ENABLE_MULTIPASS_INDEXING", "").lower() == "true"
)
ENABLE_CONTEXTUAL_RAG = os.environ.get("ENABLE_CONTEXTUAL_RAG", "").lower() == "true"

MINI_CHUNK_SIZE = 150

LARGE_CHUNK_RATIO = 4

MAX_CHUNKS_PER_DOC_BATCH = int(os.environ.get("MAX_CHUNKS_PER_DOC_BATCH") or 1000)

SKIP_METADATA_IN_CHUNK = os.environ.get("SKIP_METADATA_IN_CHUNK", "").lower() == "true"

INDEXING_SIZE_WARNING_THRESHOLD = int(
    os.environ.get("INDEXING_SIZE_WARNING_THRESHOLD") or 100 * 1024 * 1024
)

INDEXING_TRACER_INTERVAL = int(os.environ.get("INDEXING_TRACER_INTERVAL") or 0)

INDEXING_EMBEDDING_MODEL_NUM_THREADS = int(
    os.environ.get("INDEXING_EMBEDDING_MODEL_NUM_THREADS") or 8
)

MAX_DOCUMENT_CHARS = int(os.environ.get("MAX_DOCUMENT_CHARS") or 536_870_912)

SKIP_SPREADSHEET_CONTENT = (
    os.environ.get("SKIP_SPREADSHEET_CONTENT", "").lower() == "true"
)

INDEXING_WORKER_MEMORY_LIMIT_MB = int(
    os.environ.get("INDEXING_WORKER_MEMORY_LIMIT_MB") or 0
)

INDEXING_WORKER_TRACEMALLOC = (
    os.environ.get("INDEXING_WORKER_TRACEMALLOC", "").lower() == "true"
)

DOCUMENT_PUSH_ENDPOINT_URL = os.environ.get("DOCUMENT_PUSH_ENDPOINT_URL") or None
DOCUMENT_PUSH_API_KEY = os.environ.get("DOCUMENT_PUSH_API_KEY") or None
DOCUMENT_PUSH_TIMEOUT_SECONDS = float(
    os.environ.get("DOCUMENT_PUSH_TIMEOUT_SECONDS") or 30
)

MAX_FILE_SIZE_BYTES = int(
    os.environ.get("MAX_FILE_SIZE_BYTES") or 2 * 1024 * 1024 * 1024
)

MAX_EMBEDDED_IMAGES_PER_FILE = max(
    0, int(os.environ.get("MAX_EMBEDDED_IMAGES_PER_FILE") or 500)
)

MIN_EMBEDDED_IMAGE_DIMENSION_PX = max(
    0, int(os.environ.get("MIN_EMBEDDED_IMAGE_DIMENSION_PX") or 16)
)

MAX_EMBEDDED_IMAGES_PER_UPLOAD = max(
    0, int(os.environ.get("MAX_EMBEDDED_IMAGES_PER_UPLOAD") or 1000)
)

MAX_XLSX_CELLS_PER_SHEET = max(
    0, int(os.environ.get("MAX_XLSX_CELLS_PER_SHEET") or 10_000_000)
)


TABULAR_FULL_ROWS_MAX_CHUNKS = max(
    0, int(os.environ.get("TABULAR_FULL_ROWS_MAX_CHUNKS") or 3)
)
TABULAR_VALUE_CHUNKS_PER_SHEET = max(
    0, int(os.environ.get("TABULAR_VALUE_CHUNKS_PER_SHEET") or 2)
)
TABULAR_MAX_CHUNKS_PER_WORKBOOK = max(
    1, int(os.environ.get("TABULAR_MAX_CHUNKS_PER_WORKBOOK") or 24)
)

TABULAR_RECHUNK_ENABLED = (
    os.environ.get("TABULAR_RECHUNK_ENABLED", "").lower() == "true"
)

PDF_TEXT_EXTRACTION_TIMEOUT_SECONDS = float(
    os.environ.get("PDF_TEXT_EXTRACTION_TIMEOUT_SECONDS") or 120
)

USE_DOCUMENT_SUMMARY = os.environ.get("USE_DOCUMENT_SUMMARY", "true").lower() == "true"
USE_CHUNK_SUMMARY = os.environ.get("USE_CHUNK_SUMMARY", "true").lower() == "true"
AVERAGE_SUMMARY_EMBEDDINGS = (
    os.environ.get("AVERAGE_SUMMARY_EMBEDDINGS", "false").lower() == "true"
)

MAX_TOKENS_FOR_FULL_INCLUSION = 4096

DEFAULT_IMAGE_COST_CENTS = max(
    0.0, float(os.environ.get("DEFAULT_IMAGE_COST_CENTS") or 4.0)
)

DEFAULT_LLM_INPUT_COST_PER_MTOK = max(
    0.0, float(os.environ.get("DEFAULT_LLM_INPUT_COST_PER_MTOK") or 0.0)
)
DEFAULT_LLM_OUTPUT_COST_PER_MTOK = max(
    0.0, float(os.environ.get("DEFAULT_LLM_OUTPUT_COST_PER_MTOK") or 0.0)
)


MCP_TOOL_CALL_TIMEOUT_SECONDS = int(
    os.environ.get("MCP_TOOL_CALL_TIMEOUT_SECONDS") or 300
)


JOB_TIMEOUT = int(os.environ.get("JOB_TIMEOUT_SECONDS") or 60 * 60 * 6)
PERMISSION_SYNC_TIMEOUT = int(
    os.environ.get("PERMISSION_SYNC_TIMEOUT_SECONDS") or JOB_TIMEOUT
)
LOG_ONYX_MODEL_INTERACTIONS = (
    os.environ.get("LOG_ONYX_MODEL_INTERACTIONS", "").lower() == "true"
)

ENABLE_AZURE_IMAGE_CAP = os.environ.get("ENABLE_AZURE_IMAGE_CAP", "").lower() == "true"

LOG_ENDPOINT_LATENCY = os.environ.get("LOG_ENDPOINT_LATENCY", "").lower() == "true"
LOG_POSTGRES_LATENCY = os.environ.get("LOG_POSTGRES_LATENCY", "").lower() == "true"
LOG_POSTGRES_CONN_COUNTS = (
    os.environ.get("LOG_POSTGRES_CONN_COUNTS", "").lower() == "true"
)
DISABLE_TELEMETRY = os.environ.get("DISABLE_TELEMETRY", "").lower() == "true"

BRAINTRUST_PROJECT = os.environ.get("BRAINTRUST_PROJECT", "Onyx")
BRAINTRUST_API_KEY = os.environ.get("BRAINTRUST_API_KEY") or ""
BRAINTRUST_API_URL = os.environ.get("BRAINTRUST_API_URL") or ""
_braintrust_concurrency = os.environ.get("BRAINTRUST_MAX_CONCURRENCY")
BRAINTRUST_MAX_CONCURRENCY = (
    int(_braintrust_concurrency) if _braintrust_concurrency else None
)

SCHEDULED_EVAL_DATASET_NAMES = [
    name.strip()
    for name in os.environ.get("SCHEDULED_EVAL_DATASET_NAMES", "").split(",")
    if name.strip()
]
SCHEDULED_EVAL_PERMISSIONS_EMAIL = os.environ.get(
    "SCHEDULED_EVAL_PERMISSIONS_EMAIL", "roshan@onyx.app"
)
SCHEDULED_EVAL_PROJECT = os.environ.get("SCHEDULED_EVAL_PROJECT", "st-dev")

LANGFUSE_SECRET_KEY = os.environ.get("LANGFUSE_SECRET_KEY") or ""
LANGFUSE_PUBLIC_KEY = os.environ.get("LANGFUSE_PUBLIC_KEY") or ""
LANGFUSE_HOST = os.environ.get("LANGFUSE_HOST") or ""

TRACING_CONFIG_CACHE_TTL_SECONDS = float(
    os.environ.get("TRACING_CONFIG_CACHE_TTL_SECONDS") or "30"
)

USER_USAGE_TRACKING_ENABLED = (
    os.environ.get("USER_USAGE_TRACKING_ENABLED", "true").lower() != "false"
)

CUSTOM_ANSWER_VALIDITY_CONDITIONS = json.loads(
    os.environ.get("CUSTOM_ANSWER_VALIDITY_CONDITIONS", "[]")
)

SYSTEM_RECURSION_LIMIT = int(os.environ.get("SYSTEM_RECURSION_LIMIT") or "1000")

API_SERVER_THREADPOOL_SIZE = int(os.environ.get("ONYX_API_THREADPOOL_SIZE") or "0")

PARSE_WITH_TRAFILATURA = os.environ.get("PARSE_WITH_TRAFILATURA", "").lower() == "true"

_LITELLM_CUSTOM_ERROR_MESSAGE_MAPPINGS = os.environ.get(
    "LITELLM_CUSTOM_ERROR_MESSAGE_MAPPINGS", ""
)
LITELLM_CUSTOM_ERROR_MESSAGE_MAPPINGS: dict[str, str] | None = None
try:
    LITELLM_CUSTOM_ERROR_MESSAGE_MAPPINGS = cast(
        dict[str, str], json.loads(_LITELLM_CUSTOM_ERROR_MESSAGE_MAPPINGS)
    )
except json.JSONDecodeError:
    pass

AUTO_LLM_CONFIG_URL = os.environ.get(
    "AUTO_LLM_CONFIG_URL",
    "https://raw.githubusercontent.com/onyx-dot-app/onyx/main/backend/onyx/llm/well_known_providers/recommended-models.json",
)

#####
# Image Generation Configuration (DEPRECATED)
# These environment variables will be deprecated soon.
# To configure image generation, please visit the Image Generation page in the Admin Panel.
#####
# Azure Image Configurations
AZURE_IMAGE_API_VERSION = os.environ.get("AZURE_IMAGE_API_VERSION")
AZURE_IMAGE_API_KEY = os.environ.get("AZURE_IMAGE_API_KEY")
AZURE_IMAGE_API_BASE = os.environ.get("AZURE_IMAGE_API_BASE")
AZURE_IMAGE_DEPLOYMENT_NAME = os.environ.get("AZURE_IMAGE_DEPLOYMENT_NAME")

IMAGE_MODEL_NAME = os.environ.get("IMAGE_MODEL_NAME", "gpt-image-2.5-flare")
IMAGE_MODEL_PROVIDER = os.environ.get("IMAGE_MODEL_PROVIDER", "openai")

ENABLE_EMAIL_INVITES = os.environ.get("ENABLE_EMAIL_INVITES", "").lower() == "true"

# When true, GET /users is restricted to callers with READ_USERS so non-admins
# cannot enumerate the tenant directory. Off by default to preserve sharing UX.
USER_DIRECTORY_ADMIN_ONLY = (
    os.environ.get("USER_DIRECTORY_ADMIN_ONLY", "").lower() == "true"
)

NUM_FREE_TRIAL_USER_INVITES = int(os.environ.get("NUM_FREE_TRIAL_USER_INVITES", "10"))

DATA_PLANE_SECRET = os.environ.get("DATA_PLANE_SECRET", "")
EXPECTED_API_KEY = os.environ.get("EXPECTED_API_KEY", "")

CONTROL_PLANE_API_BASE_URL = os.environ.get(
    "CONTROL_PLANE_API_BASE_URL", "http://localhost:8082"
)

OAUTH_SLACK_CLIENT_ID = os.environ.get("OAUTH_SLACK_CLIENT_ID", "")
OAUTH_SLACK_CLIENT_SECRET = os.environ.get("OAUTH_SLACK_CLIENT_SECRET", "")
OAUTH_CONFLUENCE_CLOUD_CLIENT_ID = os.environ.get(
    "OAUTH_CONFLUENCE_CLOUD_CLIENT_ID", ""
)
OAUTH_CONFLUENCE_CLOUD_CLIENT_SECRET = os.environ.get(
    "OAUTH_CONFLUENCE_CLOUD_CLIENT_SECRET", ""
)
OAUTH_GOOGLE_DRIVE_CLIENT_ID = os.environ.get("OAUTH_GOOGLE_DRIVE_CLIENT_ID", "")
OAUTH_GOOGLE_DRIVE_CLIENT_SECRET = os.environ.get(
    "OAUTH_GOOGLE_DRIVE_CLIENT_SECRET", ""
)

JWT_ALGORITHM = "HS256"

#####
# API Key Configs
#####
# refers to the rounds described here: https://passlib.readthedocs.io/en/stable/lib/passlib.hash.sha256_crypt.html
_API_KEY_HASH_ROUNDS_RAW = os.environ.get("API_KEY_HASH_ROUNDS")
API_KEY_HASH_ROUNDS = (
    int(_API_KEY_HASH_ROUNDS_RAW) if _API_KEY_HASH_ROUNDS_RAW else None
)

MCP_SERVER_ENABLED = os.environ.get("MCP_SERVER_ENABLED", "").lower() == "true"
_MCP_SERVER_API_REQUEST_TIMEOUT_RAW = int(
    os.environ.get("MCP_SERVER_API_REQUEST_TIMEOUT_SECONDS") or 300
)
MCP_SERVER_API_REQUEST_TIMEOUT_SECONDS: int = (
    _MCP_SERVER_API_REQUEST_TIMEOUT_RAW
    if _MCP_SERVER_API_REQUEST_TIMEOUT_RAW > 0
    else 300
)
MCP_SERVER_HOST = os.environ.get("MCP_SERVER_HOST", "0.0.0.0")  # noqa: S104 — server bind address; intentional default for containerized deployment
MCP_SERVER_PORT = int(os.environ.get("MCP_SERVER_PORT") or 8090)

# CORS origins for MCP clients (comma-separated)
# Local dev: "http://localhost:*"
# Production: "https://trusted-client.com,https://another-client.com"
MCP_SERVER_CORS_ORIGINS = [
    origin.strip()
    for origin in os.environ.get("MCP_SERVER_CORS_ORIGINS", "").split(",")
    if origin.strip()
]

MCP_SERVER_SEARCH_RETRIEVAL_ONLY = (
    os.environ.get("MCP_SERVER_SEARCH_RETRIEVAL_ONLY", "").lower() == "true"
)


POD_NAME = os.environ.get("POD_NAME")
POD_NAMESPACE = os.environ.get("POD_NAMESPACE")


DEV_MODE = os.environ.get("DEV_MODE", "").lower() == "true"


INTEGRATION_TESTS_MODE = os.environ.get("INTEGRATION_TESTS_MODE", "").lower() == "true"

CAPTCHA_ENABLED = os.environ.get("CAPTCHA_ENABLED", "").lower() == "true"

RECAPTCHA_ENTERPRISE_PROJECT_ID = os.environ.get("RECAPTCHA_ENTERPRISE_PROJECT_ID", "")
RECAPTCHA_ENTERPRISE_API_KEY = os.environ.get("RECAPTCHA_ENTERPRISE_API_KEY", "")
RECAPTCHA_SITE_KEY = os.environ.get("RECAPTCHA_SITE_KEY", "")
RECAPTCHA_HOSTNAME_ALLOWLIST = frozenset(
    h.strip()
    for h in os.environ.get("RECAPTCHA_HOSTNAME_ALLOWLIST", "").split(",")
    if h.strip()
)
RECAPTCHA_SCORE_THRESHOLD = float(os.environ.get("RECAPTCHA_SCORE_THRESHOLD", "0.5"))

HEALTH_CHECK_BYPASS_TOKEN = os.environ.get("HEALTH_CHECK_BYPASS_TOKEN", "")

SIGNUP_RATE_LIMIT_ENABLED = (
    os.environ.get("SIGNUP_RATE_LIMIT_ENABLED", "").lower() == "true"
)

MOCK_CONNECTOR_FILE_PATH = os.environ.get("MOCK_CONNECTOR_FILE_PATH")

WEBHOOK_PUBLIC_URL = os.environ.get("WEBHOOK_PUBLIC_URL") or WEB_DOMAIN

DEFAULT_EMBEDDING_RATE_LIMIT_PERIOD_SECONDS = 60
EMBEDDING_RATE_LIMIT_MAX_WAIT_SECONDS = 60 if MULTI_TENANT else 6 * 60 * 60
MAX_EMBEDDING_RATE_LIMIT_REQUESTS = 100_000
MAX_EMBEDDING_RATE_LIMIT_PERIOD_SECONDS = 24 * 60 * 60

TARGET_AVAILABLE_TENANTS = int(os.environ.get("TARGET_AVAILABLE_TENANTS", "5"))

# Master switch for the tenant work-gating feature. Controls the `enabled`
# axis only — flipping this True puts the feature in shadow mode (compute
# the gate, log skip counts, but do not actually skip). The `enforce` axis
# is Redis-only with a hard-coded default of False, so this env flag alone
# cannot cause real tenants to be skipped. Default off.
ENABLE_TENANT_WORK_GATING = (
    os.environ.get("ENABLE_TENANT_WORK_GATING", "").lower() == "true"
)

ENABLE_CC_PAIR_ACCESS_FILTER = (
    os.environ.get("ENABLE_CC_PAIR_ACCESS_FILTER", "").lower() == "true"
)

CONNECTOR_CHECKS_ENABLED = (
    os.environ.get("CONNECTOR_CHECKS_ENABLED", "").lower() == "true"
)

# Membership TTL for the `active_tenants` sorted set. Members older than this
# are treated as inactive by the gate read path. Must be > the full-fanout
# interval so self-healing re-adds a genuinely-working tenant before their
# membership expires. Default 30 min.
TENANT_WORK_GATING_TTL_SECONDS = int(
    os.environ.get("TENANT_WORK_GATING_TTL_SECONDS", 30 * 60)
)

TENANT_WORK_GATING_FULL_FANOUT_INTERVAL_SECONDS = int(
    os.environ.get("TENANT_WORK_GATING_FULL_FANOUT_INTERVAL_SECONDS", 20 * 60)
)


DEFAULT_IMAGE_SUMMARIZATION_SYSTEM_PROMPT = """
You are an assistant for summarizing images for retrieval.
Summarize the content of the following image and be as precise as possible.
The summary will be embedded and used to retrieve the original image.
Therefore, write a concise summary of the image that is optimized for retrieval.
"""

DEFAULT_IMAGE_SUMMARIZATION_USER_PROMPT = """
Describe precisely and concisely what the image shows.
"""

IMAGE_SUMMARIZATION_SYSTEM_PROMPT = os.environ.get(
    "IMAGE_SUMMARIZATION_SYSTEM_PROMPT",
    DEFAULT_IMAGE_SUMMARIZATION_SYSTEM_PROMPT,
)

IMAGE_SUMMARIZATION_USER_PROMPT = os.environ.get(
    "IMAGE_SUMMARIZATION_USER_PROMPT",
    DEFAULT_IMAGE_SUMMARIZATION_USER_PROMPT,
)

DB_READONLY_USER: str = os.environ.get("DB_READONLY_USER", "db_readonly_user")
DB_READONLY_PASSWORD: str = urllib.parse.quote_plus(
    os.environ.get("DB_READONLY_PASSWORD") or "password"
)

FILE_STORE_BACKEND = os.environ.get("FILE_STORE_BACKEND", "s3")

S3_FILE_STORE_BUCKET_NAME = (
    os.environ.get("S3_FILE_STORE_BUCKET_NAME") or "onyx-file-store-bucket"
)
S3_FILE_STORE_PREFIX = os.environ.get("S3_FILE_STORE_PREFIX") or "onyx-files"
S3_ENDPOINT_URL = os.environ.get("S3_ENDPOINT_URL")
S3_VERIFY_SSL = os.environ.get("S3_VERIFY_SSL", "").lower() == "true"

S3_AWS_ACCESS_KEY_ID = os.environ.get("S3_AWS_ACCESS_KEY_ID")
S3_AWS_SECRET_ACCESS_KEY = os.environ.get("S3_AWS_SECRET_ACCESS_KEY")

DEFAULT_OBJECT_STORAGE_CREDENTIAL = "minioadmin"


def _uses_default_object_storage_credentials(
    s3_endpoint_url: str | None,
    access_key: str | None,
    secret_key: str | None,
) -> bool:
    if not s3_endpoint_url:
        return False
    return DEFAULT_OBJECT_STORAGE_CREDENTIAL in (access_key, secret_key)


if _uses_default_object_storage_credentials(
    S3_ENDPOINT_URL, S3_AWS_ACCESS_KEY_ID, S3_AWS_SECRET_ACCESS_KEY
):
    logger.warning(
        "Object storage is using the well-known default 'minioadmin' credentials. "
        "Anyone who can reach the S3 endpoint can read or modify stored files "
        "(uploaded documents, file-store objects). Set S3_AWS_ACCESS_KEY_ID / "
        "S3_AWS_SECRET_ACCESS_KEY to strong, unique values before deploying to "
        "production."
    )

S3_GENERATE_LOCAL_CHECKSUM = (
    os.environ.get("S3_GENERATE_LOCAL_CHECKSUM", "").lower() == "true"
)

FILE_STORE_PRESIGN_DEFAULT_TTL_SECONDS = 5 * 60
FILE_STORE_PRESIGN_MAX_TTL_SECONDS = 15 * 60
FILE_STORE_PRESIGN_MAX_UPLOAD_BYTES = 5 * 1024 * 1024 * 1024

BUNDLED_LEGACY_MINIO_ENDPOINT_URL = "http://minio:9000"


def _runs_on_legacy_minio(file_store_backend: str, s3_endpoint_url: str | None) -> bool:
    return (
        file_store_backend == FileStoreType.S3
        and (s3_endpoint_url or "").rstrip("/") == BUNDLED_LEGACY_MINIO_ENDPOINT_URL
    )


if _runs_on_legacy_minio(FILE_STORE_BACKEND, S3_ENDPOINT_URL):
    logger.warning(
        "Files are still stored in the legacy MinIO service, which a later "
        "release removes. Set S3_ENDPOINT_URL=http://object-store:8333 and "
        "S3_LEGACY_ENDPOINT_URL=%s in .env and run `docker compose up -d`, "
        "or run `onyx-cli deploy upgrade`.",
        BUNDLED_LEGACY_MINIO_ENDPOINT_URL,
    )

_legacy_endpoint_url = os.environ.get("S3_LEGACY_ENDPOINT_URL") or None
S3_LEGACY_ENDPOINT_URL = (
    _legacy_endpoint_url if _legacy_endpoint_url != S3_ENDPOINT_URL else None
)
S3_LEGACY_AWS_ACCESS_KEY_ID = (
    os.environ.get("S3_LEGACY_AWS_ACCESS_KEY_ID") or S3_AWS_ACCESS_KEY_ID
)
S3_LEGACY_AWS_SECRET_ACCESS_KEY = (
    os.environ.get("S3_LEGACY_AWS_SECRET_ACCESS_KEY") or S3_AWS_SECRET_ACCESS_KEY
)
LEGACY_COPY_SETTLE_SECONDS = int(os.environ.get("LEGACY_COPY_SETTLE_SECONDS") or 600)
LEGACY_COPY_WORKERS = int(os.environ.get("LEGACY_COPY_WORKERS") or 16)
LEGACY_COPY_ALL_OBJECTS = (
    os.environ.get("LEGACY_COPY_ALL_OBJECTS", "").lower() == "true"
)

GCS_FILE_STORE_BUCKET_NAME = os.environ.get("GCS_FILE_STORE_BUCKET_NAME") or None
GCS_FILE_STORE_PREFIX = os.environ.get("GCS_FILE_STORE_PREFIX") or "onyx-files"
GCS_PROJECT_ID = os.environ.get("GCS_PROJECT_ID") or None
GCS_SERVICE_ACCOUNT_KEY_PATH = os.environ.get("GCS_SERVICE_ACCOUNT_KEY_PATH") or None
GCS_SERVICE_ACCOUNT_KEY_JSON = os.environ.get("GCS_SERVICE_ACCOUNT_KEY_JSON") or None

AZURE_FILE_STORE_CONTAINER_NAME = (
    os.environ.get("AZURE_FILE_STORE_CONTAINER_NAME") or None
)
AZURE_FILE_STORE_PREFIX = os.environ.get("AZURE_FILE_STORE_PREFIX") or "onyx-files"
AZURE_STORAGE_ACCOUNT_NAME = os.environ.get("AZURE_STORAGE_ACCOUNT_NAME") or None
# Full blob endpoint URL. When unset, derived from the account name as
# https://<account>.blob.core.windows.net. Set explicitly for Azurite or
# sovereign clouds (e.g. *.blob.core.usgovcloudapi.net).
AZURE_STORAGE_ACCOUNT_URL = os.environ.get("AZURE_STORAGE_ACCOUNT_URL") or None
AZURE_STORAGE_CONNECTION_STRING = (
    os.environ.get("AZURE_STORAGE_CONNECTION_STRING") or None
)
AZURE_STORAGE_ACCOUNT_KEY = os.environ.get("AZURE_STORAGE_ACCOUNT_KEY") or None


OPENAI_DEFAULT_API_KEY = os.environ.get("OPENAI_DEFAULT_API_KEY")
ANTHROPIC_DEFAULT_API_KEY = os.environ.get("ANTHROPIC_DEFAULT_API_KEY")
COHERE_DEFAULT_API_KEY = os.environ.get("COHERE_DEFAULT_API_KEY")
VERTEXAI_DEFAULT_CREDENTIALS = os.environ.get("VERTEXAI_DEFAULT_CREDENTIALS")
VERTEXAI_DEFAULT_LOCATION = os.environ.get("VERTEXAI_DEFAULT_LOCATION", "global")
OPENROUTER_DEFAULT_API_KEY = os.environ.get("OPENROUTER_DEFAULT_API_KEY")
AUTO_PROVISION_DEFAULT_LLM_PROVIDERS = (
    os.environ.get("AUTO_PROVISION_DEFAULT_LLM_PROVIDERS", "true").lower() == "true"
)

AUTO_PROVISION_DEFAULT_EXTERNAL_APPS = (
    os.environ.get("AUTO_PROVISION_DEFAULT_EXTERNAL_APPS", "false").lower() == "true"
)

EXT_APP_SLACK_CLIENT_ID = os.environ.get("EXT_APP_SLACK_CLIENT_ID", "")
EXT_APP_SLACK_CLIENT_SECRET = os.environ.get("EXT_APP_SLACK_CLIENT_SECRET", "")
EXT_APP_GMAIL_CLIENT_ID = os.environ.get("EXT_APP_GMAIL_CLIENT_ID", "")
EXT_APP_GMAIL_CLIENT_SECRET = os.environ.get("EXT_APP_GMAIL_CLIENT_SECRET", "")
EXT_APP_GOOGLE_CALENDAR_CLIENT_ID = os.environ.get(
    "EXT_APP_GOOGLE_CALENDAR_CLIENT_ID", ""
)
EXT_APP_GOOGLE_CALENDAR_CLIENT_SECRET = os.environ.get(
    "EXT_APP_GOOGLE_CALENDAR_CLIENT_SECRET", ""
)
EXT_APP_GOOGLE_DRIVE_CLIENT_ID = os.environ.get("EXT_APP_GOOGLE_DRIVE_CLIENT_ID", "")
EXT_APP_GOOGLE_DRIVE_CLIENT_SECRET = os.environ.get(
    "EXT_APP_GOOGLE_DRIVE_CLIENT_SECRET", ""
)
EXT_APP_LINEAR_CLIENT_ID = os.environ.get("EXT_APP_LINEAR_CLIENT_ID", "")
EXT_APP_LINEAR_CLIENT_SECRET = os.environ.get("EXT_APP_LINEAR_CLIENT_SECRET", "")
EXT_APP_GITHUB_CLIENT_ID = os.environ.get("EXT_APP_GITHUB_CLIENT_ID", "")
EXT_APP_GITHUB_CLIENT_SECRET = os.environ.get("EXT_APP_GITHUB_CLIENT_SECRET", "")
EXT_APP_HUBSPOT_CLIENT_ID = os.environ.get("EXT_APP_HUBSPOT_CLIENT_ID", "")
EXT_APP_HUBSPOT_CLIENT_SECRET = os.environ.get("EXT_APP_HUBSPOT_CLIENT_SECRET", "")
EXT_APP_NOTION_CLIENT_ID = os.environ.get("EXT_APP_NOTION_CLIENT_ID", "")
EXT_APP_NOTION_CLIENT_SECRET = os.environ.get("EXT_APP_NOTION_CLIENT_SECRET", "")

INSTANCE_TYPE = (
    "managed"
    if os.environ.get("IS_MANAGED_INSTANCE", "").lower() == "true"
    else "cloud"
    if MULTI_TENANT
    else "self_hosted"
)


DISCORD_BOT_TOKEN = os.environ.get("DISCORD_BOT_TOKEN")
DISCORD_BOT_INVOKE_CHAR = os.environ.get("DISCORD_BOT_INVOKE_CHAR", "!")


STRIPE_PUBLISHABLE_KEY_URL = (
    "https://onyx-stripe-public.s3.amazonaws.com/publishable-key.txt"
)
STRIPE_PUBLISHABLE_KEY_OVERRIDE = os.environ.get("STRIPE_PUBLISHABLE_KEY")
