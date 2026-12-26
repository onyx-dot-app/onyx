"""Constants for release notes functionality."""

GITHUB_RAW_BASE_URL = (
    "https://raw.githubusercontent.com/onyx-dot-app/onyx/docs/live/documentation"
)
GITHUB_CHANGELOG_RAW_URL = f"{GITHUB_RAW_BASE_URL}/changelog.mdx"

DOCS_CHANGELOG_BASE_URL = "https://docs.onyx.app/changelog"

FETCH_TIMEOUT = 60.0

REDIS_KEY_PREFIX = "release_notes:"
REDIS_KEY_FETCHED_AT = f"{REDIS_KEY_PREFIX}fetched_at"
REDIS_KEY_ETAG = f"{REDIS_KEY_PREFIX}etag"

# Cache TTL: 24 hours
REDIS_CACHE_TTL = 60 * 60 * 24

AUTO_REFRESH_THRESHOLD_SECONDS = 60 * 60
