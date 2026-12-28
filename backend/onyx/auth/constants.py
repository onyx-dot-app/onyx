"""Authentication constants shared across auth modules."""

from datetime import timedelta

from onyx.db.enums import Permission

API_KEY_PREFIX = "on_"
DEPRECATED_API_KEY_PREFIX = "dn_"
API_KEY_LENGTH = 192

PAT_PREFIX = "onyx_pat_"
PAT_LENGTH = 192

OAUTH_PROVIDER_ACCESS_TOKEN_PREFIX = "onyx_oat_"
OAUTH_PROVIDER_REFRESH_TOKEN_PREFIX = "onyx_ort_"
OAUTH_PROVIDER_CODE_PREFIX = "onyx_oac_"
# Every OAuth provider grant carries all of these scopes. Older grants carry
# a subset that holds read:search.
OAUTH_PROVIDER_SCOPES = (
    Permission.READ_SEARCH.value,
    Permission.READ_CHAT.value,
    Permission.WRITE_CHAT.value,
)
OAUTH_PROVIDER_SECRET_PATTERN = r"[A-Za-z0-9_-]{43}"
OAUTH_PROVIDER_TENANT_PATTERN = r"[A-Za-z0-9_-]{1,63}"
OAUTH_PROVIDER_MAX_URL_LENGTH = 2048
# The DNS limit for a hostname without its trailing dot.
OAUTH_PROVIDER_MAX_HOST_LENGTH = 253
AUTHORIZATION_REQUEST_TTL_SECONDS = 10 * 60
AUTHORIZATION_CODE_TTL_SECONDS = 60
OAUTH_PROVIDER_ACCESS_LIFETIME = timedelta(minutes=15)
OAUTH_PROVIDER_GRANT_LIFETIME = timedelta(days=30)
OAUTH_PROVIDER_CLIENT_IDLE_LIFETIME = timedelta(days=90)
OAUTH_PROVIDER_UNGRANTED_CLIENT_LIFETIME = timedelta(hours=24)
OAUTH_PROVIDER_MAX_UNGRANTED_CLIENTS_PER_SOURCE_PER_HOUR = 20
OAUTH_PROVIDER_MAX_UNGRANTED_CLIENTS_PER_HOUR = 10000
OAUTH_PROVIDER_MAX_NEW_DYNAMIC_CLIENTS_PER_USER = 25
NO_STORE_HEADERS = {"Cache-Control": "no-store", "Pragma": "no-cache"}

# SCIM constants. Defined here rather than in `ee` so that tenant extraction in
# `onyx.auth.utils` can recognise a SCIM token without importing from `ee`.
SCIM_TOKEN_PREFIX = "onyx_scim_"
SCIM_TOKEN_LENGTH = 48

# In a multi-tenant deployment each of these tokens names its workspace:
# <prefix><tenant>.<random>.
WORKSPACE_TOKEN_PREFIXES = [
    API_KEY_PREFIX,
    DEPRECATED_API_KEY_PREFIX,
    PAT_PREFIX,
    SCIM_TOKEN_PREFIX,
]

API_KEY_HEADER_NAME = "Authorization"
API_KEY_HEADER_ALTERNATIVE_NAME = "X-Onyx-Authorization"
BEARER_PREFIX = "Bearer "
# Longest real token is 455 chars: `onyx_pat_` + a 63-char tenant ID URL-encoded
# (worst case 189) + `.` + token_urlsafe(192) (256). Rejecting longer input
# bounds hashing cost (`dn_` keys use sha256_crypt, which scales with length).
MAX_BEARER_TOKEN_LENGTH = 512
