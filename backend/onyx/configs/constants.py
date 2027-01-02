import logging
import os
import platform
import re
import socket
from enum import Enum, StrEnum, auto

ONYX_DEFAULT_APPLICATION_NAME = "Onyx"
ONYX_DISCORD_URL = "https://discord.gg/4NA5SbzrWb"
ONYX_UTM_SOURCE = "onyx_app"
SLACK_USER_TOKEN_PREFIX = "xoxp-"
ONYX_EMAILABLE_LOGO_MAX_DIM = 512

# The mask_string() function in encryption.py uses "•" (U+2022 BULLET) to mask secrets.
MASK_CREDENTIAL_CHAR = "\u2022"
# What mask_string returns for strings < 14 chars: twelve bullets.
MASK_CREDENTIAL_SHORT = MASK_CREDENTIAL_CHAR * 12
# Pattern produced by mask_string for strings >= 14 chars: "abcd...wxyz" (exactly 11 chars)
MASK_CREDENTIAL_LONG_RE = re.compile(r"^.{4}\.{3}.{4}$")

# stored in the `metadata` of a chunk. Used to signify that this chunk should
# not be used for QA. For example, Google Drive file types which can't be parsed
# are still useful as a search result but not for QA.
IGNORE_FOR_QA = "ignore_for_qa"
PUBLIC_DOC_PAT = "PUBLIC"
ID_SEPARATOR = ":;:"
DEFAULT_BOOST = 0

# Tag for endpoints that should be included in the public API documentation
PUBLIC_API_TAGS: list[str | Enum] = ["public"]

# Cookies
# Configurable via env so multiple deployments sharing a hostname (e.g. parallel
# local worktrees on different ports of localhost) can keep their auth cookies
# separate — cookies are scoped by host, not port. The frontend reads the same
# AUTH_COOKIE_NAME so the Next proxy / auth checks look for the matching cookie.
FASTAPI_USERS_AUTH_COOKIE_NAME = (
    os.environ.get("AUTH_COOKIE_NAME") or "fastapiusersauth"
)
ANONYMOUS_USER_COOKIE_NAME = "onyx_anonymous_user"
# Locale cookie the Next.js server layout reads to render the UI language.
# The backend owns this cookie: PATCH /user/language and GET /me set it from
# the user's stored preference. Name must match web/src/i18n/config.ts.
NEXT_LOCALE_COOKIE_NAME = "NEXT_LOCALE"
# Appearance cookie the Next.js server layout reads to render the user's fonts
# and motion preference on first paint. The backend owns it like NEXT_LOCALE:
# PATCH /user/appearance and GET /me set it. Name must match
# web/src/lib/appearance/preferences.ts.
APPEARANCE_COOKIE_NAME = "onyx_appearance"
# Holds the code from a Cloud sign-up link (`?signup_code=`) until the sign-up
# ends. The Next proxy sets it. Name must match web/src/lib/auth/paths.ts.
SIGNUP_CODE_COOKIE_NAME = "onyx_signup_code"

# ID used in UserInfo API responses for anonymous users (not a UUID, just a string identifier)
ANONYMOUS_USER_INFO_ID = "__anonymous_user__"
# Placeholder user for migrating no-auth data to first registered user
NO_AUTH_PLACEHOLDER_USER_UUID = "00000000-0000-0000-0000-000000000001"
NO_AUTH_PLACEHOLDER_USER_EMAIL = "no-auth-placeholder@onyx.app"
# Real anonymous user in DB for anonymous access feature
ANONYMOUS_USER_UUID = "00000000-0000-0000-0000-000000000002"
ANONYMOUS_USER_EMAIL = "anonymous@onyx.app"


# For chunking/processing chunks
RETURN_SEPARATOR = "\n\r\n"
SECTION_SEPARATOR = "\n\n"
# For combining attributes, doesn't have to be unique/perfect to work
INDEX_SEPARATOR = "==="

# For File Connector Metadata override file
ONYX_METADATA_FILENAME = ".onyx_metadata.json"

#####
# Version Pattern Configs
#####
# Version patterns for Docker image tags
STABLE_VERSION_PATTERN = re.compile(r"^v(\d+)\.(\d+)\.(\d+)$")
DEV_VERSION_PATTERN = re.compile(r"^v(\d+)\.(\d+)\.(\d+)-beta\.(\d+)$")

DEFAULT_PERSONA_ID = 0

DEFAULT_CC_PAIR_ID = 1


# Postgres connection constants for application_name
POSTGRES_WEB_APP_NAME = "web"
POSTGRES_CELERY_BEAT_APP_NAME = "celery_beat"
POSTGRES_CELERY_WORKER_PRIMARY_APP_NAME = "celery_worker_primary"
POSTGRES_CELERY_WORKER_LIGHT_APP_NAME = "celery_worker_light"
POSTGRES_CELERY_WORKER_DOCPROCESSING_APP_NAME = "celery_worker_docprocessing"
POSTGRES_CELERY_WORKER_DOCFETCHING_APP_NAME = "celery_worker_docfetching"
POSTGRES_CELERY_WORKER_DOCCONVERSION_APP_NAME = "celery_worker_docconversion"
POSTGRES_CELERY_WORKER_INDEXING_CHILD_APP_NAME = "celery_worker_indexing_child"
POSTGRES_CELERY_WORKER_HEAVY_APP_NAME = "celery_worker_heavy"
POSTGRES_CELERY_WORKER_MONITORING_APP_NAME = "celery_worker_monitoring"
POSTGRES_CELERY_WORKER_USER_FILE_PROCESSING_APP_NAME = (
    "celery_worker_user_file_processing"
)
POSTGRES_CELERY_WORKER_SCHEDULED_TASKS_APP_NAME = "celery_worker_scheduled_tasks"
POSTGRES_UNKNOWN_APP_NAME = "unknown"

SSL_CERT_FILE = "bundle.pem"
# API Keys
DANSWER_API_KEY_PREFIX = "API_KEY__"
DANSWER_API_KEY_DUMMY_EMAIL_DOMAIN = "onyxapikey.ai"
UNNAMED_KEY_PLACEHOLDER = "Unnamed"
DISCORD_SERVICE_API_KEY_NAME = "discord-bot-service"
SLACK_SERVICE_ACCOUNT_NAME = "slack-bot-service"
SLACK_SERVICE_ACCOUNT_EMAIL = (
    f"{DANSWER_API_KEY_PREFIX}{SLACK_SERVICE_ACCOUNT_NAME}"
    f"@{DANSWER_API_KEY_DUMMY_EMAIL_DOMAIN}"
).lower()

# Key-Value store keys
KV_PASSWORD_AUTH_ENABLED_KEY = "password_auth_enabled_override"
KV_DEFAULT_PASSWORD_LOCKDOWN_PENDING_KEY = "default_password_lockdown_pending"
KV_ALLOW_SAME_PROVIDER_SUBJECT_RELINK_KEY = (
    "allow_same_provider_subject_relink_override"
)
KV_ALLOW_RENAMED_ACCOUNT_CLAIM_KEY = "allow_renamed_account_claim_override"
KV_EMAIL_DOMAINS_RESTRICTED_KEY = "email_domains_restricted_override"
KV_LEGACY_SAML_IMPORTED_KEY = "legacy_saml_conf_imported"
KV_REINDEX_KEY = "needs_reindexing"
KV_UNSTRUCTURED_API_KEY = "unstructured_api_key"
KV_USER_STORE_KEY = "INVITED_USERS"
KV_PENDING_USERS_KEY = "PENDING_USERS"
KV_ANONYMOUS_USER_PREFERENCES_KEY = "anonymous_user_preferences"
KV_ANONYMOUS_USER_PERSONALIZATION_KEY = "anonymous_user_personalization"
KV_CRED_KEY = "credential_id_{}"
KV_GEN_AI_KEY_CHECK_TIME = "genai_api_key_last_check_time"
KV_SETTINGS_KEY = "onyx_settings"
KV_CUSTOMER_UUID_KEY = "customer_uuid"
KV_ENTERPRISE_SETTINGS_KEY = "onyx_enterprise_settings"
KV_CUSTOM_ANALYTICS_SCRIPT_KEY = "__custom_analytics_script__"
KV_KG_CONFIG_KEY = "kg_config"
KV_CC_PAIR_IDS_BACKFILL_PROGRESS_KEY = "opensearch_cc_pair_ids_backfill_progress"
KV_TABULAR_RECHUNK_PROGRESS_KEY = "tabular_rechunk_progress"
KV_SUGGESTED_QUESTIONS_POOL_KEY = "suggested_questions_pool"
KV_SUGGESTED_QUESTIONS_USER_KEY = "suggested_questions_user:{}"
KV_PLAYGROUND_ONBOARDING_KEY = "playground_onboarding"
# Formatted with the user id: the lifecycle emails sent to that person.
KV_LIFECYCLE_EMAILS_KEY = "lifecycle_emails:{}"
# Formatted with the user id: when that person unsubscribed from the optional
# lifecycle emails. It is not in the sent record, because older code rewrites
# that record without it.
KV_LIFECYCLE_EMAILS_OPT_OUT_KEY = "lifecycle_emails_opt_out:{}"

# NOTE: we use this timeout / 4 in various places to refresh a lock
# might be worth separating this timeout into separate timeouts for each situation
# One pass of the incognito cleanup sweep. Leftovers wait for the next pass
# rather than holding the beat lock past its timeout.
INCOGNITO_FILE_CLEANUP_BATCH = 200


def lock_timeout_from_env(name: str, default: int, minimum: int = 1) -> int:
    """A Redis lock TTL in seconds that an operator may set through the env.

    Values under ``minimum`` would break the guard (0 is a lock with no TTL that
    a crashed worker leaves stuck forever, negatives fail acquisition, and a
    lock refreshed on a fixed cadence must outlive that cadence), so a bad
    override falls back to the default loudly: an operator who set a TTL needs
    to know it is not in effect."""
    raw: str | None = os.environ.get(name)
    value: int
    try:
        value = int(raw) if raw else default
    except ValueError:
        value = minimum - 1
    if value >= minimum:
        return value
    logging.getLogger(__name__).warning(
        "Ignoring invalid %s=%r (must be an integer of at least %d seconds); "
        "using the %ds default.",
        name,
        raw,
        minimum,
        default,
    )
    return default


CELERY_GENERIC_BEAT_LOCK_TIMEOUT = 120

# Beat lock for one document-index sync pass, reacquired every quarter of its
# TTL. A step that outruns it loses the lock and aborts the pass, so large
# tenants raise it.
CELERY_DOCUMENT_SYNC_BEAT_LOCK_TIMEOUT: int = lock_timeout_from_env(
    "CELERY_DOCUMENT_SYNC_BEAT_LOCK_TIMEOUT", 120
)


CELERY_PRIMARY_WORKER_LOCK_TIMEOUT = 120


# hard timeout applied by the watchdog to the indexing connector run
# to handle hung connectors
CELERY_INDEXING_WATCHDOG_CONNECTOR_TIMEOUT = 3 * 60 * 60  # 3 hours (in seconds)

# how long the indexing watchdog waits for a spawned subprocess to exit after
# SIGTERM before escalating to SIGKILL. Kept short because we only fall into this
# code path once we have already decided the process needs to die.
CELERY_INDEXING_WATCHDOG_SIGTERM_GRACE_SECONDS = 10  # seconds

# The indexing beat runs every 15 s, so a late kick of its check has no value.
CHECK_FOR_INDEXING_EXPIRES_SECONDS = 60

# Heartbeat interval for indexing worker liveness detection
INDEXING_WORKER_HEARTBEAT_INTERVAL = 30  # seconds

# Permission and group sync attempts hold a lease in Postgres: the worker renews
# heartbeat_at on this interval, and the beat reaper fails attempts whose lease
# is older than the timeout.
PERMISSION_SYNC_HEARTBEAT_INTERVAL = 60  # seconds
PERMISSION_SYNC_LEASE_TIMEOUT = 15 * 60  # seconds
# A group sync still running this long past PERMISSION_SYNC_TIMEOUT is hung (its
# own timeout check never ran), so its lease stops renewing and the reaper
# frees its row.
PERMISSION_SYNC_LEASE_OVERRUN = 10 * 60  # seconds
# A worker that could not renew for this long stops writing, before the reaper
# can fail its attempt and let a replacement start.
PERMISSION_SYNC_LEASE_SELF_EXPIRY = (
    PERMISSION_SYNC_LEASE_TIMEOUT - 2 * PERMISSION_SYNC_HEARTBEAT_INTERVAL
)
# A doc permission sync has no time limit: a crawl that keeps yielding may run
# for days. One with no progress for this long is stuck, so the reaper fails
# its attempt, which stops the worker and lets a replacement start.
PERMISSION_SYNC_STALL_TIMEOUT = 60 * 60  # seconds
# Celery drops a doc permission sync task that waited longer than this in the
# queue. The reaper fails its NOT_STARTED attempt once the task can no longer run.
PERMISSION_SYNC_TASK_EXPIRES = 6 * 60 * 60  # seconds
# A NOT_STARTED attempt this old whose task is not in the broker queue lost its
# task (e.g. a Redis restart without persistence), so the reaper fails it.
PERMISSION_SYNC_LOST_TASK_GRACE = 10 * 60  # seconds
# Celery drops a targeted reindex task that waited longer than this in the
# queue. The stale-job validator then fails its NOT_STARTED job.
TARGETED_REINDEX_TASK_EXPIRES = 10 * 60  # seconds
TARGETED_REINDEX_TIMEOUT = 30 * 60  # seconds

# Celery drops a user-started export task that waited longer than this. The
# hourly export cleanup fails its job once the expiry and the grace have passed.
USER_EXPORT_TASK_EXPIRES = 60 * 60  # seconds
USER_JOB_LOST_TASK_GRACE = 5 * 60  # seconds

PRUNING_GENERATOR_TASK_EXPIRES = 10 * 60  # seconds

# needs to be long enough to cover the maximum time it takes to download an object
# if we can get callbacks as object bytes download, we could lower this a lot.
CELERY_PRUNING_LOCK_TIMEOUT = 3600  # 1 hour (in seconds)

CELERY_USER_FILE_PROCESSING_LOCK_TIMEOUT = 30 * 60  # 30 minutes (in seconds)

# How long a queued user-file task is valid before workers discard it.
# Should be longer than the beat interval (20 s) but short enough to prevent
# indefinite queue growth.  Workers drop tasks older than this without touching
# the DB, so a shorter value = faster drain of stale duplicates.
CELERY_USER_FILE_PROCESSING_TASK_EXPIRES = 60  # 1 minute (in seconds)

# Maximum number of tasks allowed in the user-file-processing queue before the
# beat generator stops adding more.  Prevents unbounded queue growth when workers
# fall behind.
USER_FILE_PROCESSING_MAX_QUEUE_DEPTH = 500

# Pickups a user file gets before it is marked FAILED. A worker killed
# mid-file (OOM) leaves the row PROCESSING, and the beat task would
# otherwise re-enqueue it forever.
USER_FILE_PROCESSING_MAX_ATTEMPTS = 3

# Pickups a published file's indexing gets before its artifact is marked
# FAILED, for the same reason.
CHAT_ARTIFACT_INDEX_MAX_ATTEMPTS = 3

# How long a queued user-file-project-sync task remains valid.
# Should be short enough to discard stale queue entries under load while still
# allowing workers enough time to pick up new tasks.
CELERY_USER_FILE_PROJECT_SYNC_TASK_EXPIRES = 60  # 1 minute (in seconds)

# Max queue depth before user-file-project-sync producers stop enqueuing.
# This applies backpressure when workers are falling behind.
USER_FILE_PROJECT_SYNC_MAX_QUEUE_DEPTH = 500

CELERY_USER_FILE_PROJECT_SYNC_LOCK_TIMEOUT = 5 * 60  # 5 minutes (in seconds)

# How long a queued user-file-delete task is valid before workers discard it.
# Mirrors the processing task expiry to prevent indefinite queue growth when
# files are stuck in DELETING status and the beat keeps re-enqueuing them.
CELERY_USER_FILE_DELETE_TASK_EXPIRES = 60  # 1 minute (in seconds)

# Per-doc metadata-sync task expiry: bounds queue growth if consumers stall. An
# expired task's doc stays needs_sync / secondary_only_sync_pending and is
# re-enqueued on the next document index sync beat pass, so dropping it is safe.
CELERY_DOCUMENT_SYNC_TASK_EXPIRES = 60 * 60  # 1 hour (in seconds)

# Generous: a big prune can queue thousands of cleanup tasks on a busy fleet.
CELERY_DOCUMENT_CLEANUP_TASK_EXPIRES = 6 * 60 * 60  # 6 hours (in seconds)

# Scheduled prune interval of personal index user pairs when the template sets
# none. The prune is their safety net, not the happy path (that is the re-check).
PERSONAL_INDEX_DEFAULT_PRUNE_FREQ_S = 30 * 24 * 60 * 60  # 30 days

# The cleanup checks send a task for every stale row on each run and do not
# track what is queued. A worker drops a copy older than the check interval
# when it takes it: the next run has sent the row again.
CELERY_CHECKPOINT_CLEANUP_TASK_EXPIRES = 60 * 60  # 1 hour (in seconds)
CELERY_INDEX_ATTEMPT_CLEANUP_TASK_EXPIRES = 30 * 60  # 30 minutes (in seconds)

# Max queue depth before the delete beat stops enqueuing more delete tasks.
USER_FILE_DELETE_MAX_QUEUE_DEPTH = 500

# Chat-retention (TTL) cleanup tuning. Each delete task removes the oldest
# CHAT_TTL_DELETE_BATCH_SIZE expired sessions and chains the next task, so
# deletion drains one batch at a time on the light queue and interleaves with
# the other light-queue work instead of running as one long task.
CHAT_TTL_DELETE_BATCH_SIZE = 100
# How long a queued delete task is valid before workers discard it. Bounds queue
# growth; if a task expires the beat starts a fresh chain on its next run.
CELERY_CHAT_TTL_DELETE_TASK_EXPIRES = 60 * 60  # 1 hour (in seconds)

DANSWER_REDIS_FUNCTION_LOCK_PREFIX = "da_function_lock:"

TMP_DRALPHA_PERSONA_NAME = "KG Beta"


class DocumentSource(str, Enum):
    # Special case, document passed in via Onyx APIs without specifying a source type
    INGESTION_API = "ingestion_api"
    SLACK = "slack"
    WEB = "web"
    GOOGLE_DRIVE = "google_drive"
    GMAIL = "gmail"
    GITHUB = "github"
    GITBOOK = "gitbook"
    GITLAB = "gitlab"
    GURU = "guru"
    BOOKSTACK = "bookstack"
    OUTLINE = "outline"
    CONFLUENCE = "confluence"
    JIRA = "jira"
    SLAB = "slab"
    PRODUCTBOARD = "productboard"
    FILE = "file"
    CODA = "coda"
    CANVAS = "canvas"
    NOTION = "notion"
    ZULIP = "zulip"
    LINEAR = "linear"
    HUBSPOT = "hubspot"
    DOCUMENT360 = "document360"
    GONG = "gong"
    GOOGLE_SITES = "google_sites"
    ZENDESK = "zendesk"
    LOOPIO = "loopio"
    BOX = "box"
    DROPBOX = "dropbox"
    SHAREPOINT = "sharepoint"
    ONEDRIVE = "onedrive"
    TEAMS = "teams"
    OUTLOOK = "outlook"
    SALESFORCE = "salesforce"
    DISCOURSE = "discourse"
    AXERO = "axero"
    CLICKUP = "clickup"
    MEDIAWIKI = "mediawiki"
    WIKIPEDIA = "wikipedia"
    ASANA = "asana"
    S3 = "s3"
    R2 = "r2"
    GOOGLE_CLOUD_STORAGE = "google_cloud_storage"
    OCI_STORAGE = "oci_storage"
    XENFORO = "xenforo"
    NOT_APPLICABLE = "not_applicable"
    DISCORD = "discord"
    FRESHDESK = "freshdesk"
    FIREFLIES = "fireflies"
    ZOOM = "zoom"
    EGNYTE = "egnyte"
    AIRTABLE = "airtable"
    HIGHSPOT = "highspot"
    DRUPAL_WIKI = "drupal_wiki"

    IMAP = "imap"
    BITBUCKET = "bitbucket"
    TESTRAIL = "testrail"
    BRAINTRUST = "braintrust"
    LUMAPPS = "lumapps"
    YOUTRACK = "youtrack"
    AZURE_DATALAKE = "azure_datalake"
    SMB = "smb"
    DEALCLOUD = "dealcloud"
    JIRA_SERVICE_MANAGEMENT = "jira_service_management"

    # Special case just for integration tests
    MOCK_CONNECTOR = "mock_connector"
    # Special case for user files
    USER_FILE = "user_file"
    # Files the model published in a chat (chat_artifact), each indexed as one
    # document visible only to the chat's owner
    CHAT_ARTIFACT = "chat_artifact"
    # Raw files for Craft sandbox access (xlsx, pptx, docx, etc.)
    # Uses RAW_BINARY processing mode - no text extraction
    CRAFT_FILE = "craft_file"


class FederatedConnectorSource(str, Enum):
    FEDERATED_SLACK = "federated_slack"

    def to_non_federated_source(self) -> DocumentSource | None:
        if self == FederatedConnectorSource.FEDERATED_SLACK:
            return DocumentSource.SLACK
        return None


class NotificationType(str, Enum):
    REINDEX = "reindex"
    PERSONA_SHARED = "persona_shared"
    TRIAL_ENDS_TWO_DAYS = "two_day_trial_ending"  # 2 days left in trial
    RELEASE_NOTES = "release_notes"
    ASSISTANT_FILES_READY = "assistant_files_ready"
    FEATURE_ANNOUNCEMENT = "feature_announcement"
    SYSTEM_ANNOUNCEMENT = "system_announcement"  # admin-authored site-wide banner
    CONNECTOR_REPEATED_ERRORS = "connector_repeated_errors"
    CONNECTOR_INVALID = "connector_invalid"
    LICENSE_EXPIRY_WARNING = "license_expiry_warning"
    SCHEDULED_TASK_FAILED = "scheduled_task_failed"
    SCHEDULED_TASK_AWAITING_APPROVAL = "scheduled_task_awaiting_approval"
    SCHEDULED_TASK_PRE_APPROVED_ACTION = "scheduled_task_pre_approved_action"
    SCHEDULED_TASK_NEEDS_SIGN_IN = "scheduled_task_needs_sign_in"
    SCHEDULED_TASK_INTEGRATION_REMOVED = "scheduled_task_integration_removed"
    SCHEDULED_TASK_PAUSED = "scheduled_task_paused"
    # A critical issue on the OpenSearch cluster, for full admins.
    OPENSEARCH_CLUSTER_ISSUE = "opensearch_cluster_issue"
    # An admin denied the user's request to publish a skill version.
    SKILL_REVIEW_DENIED = "skill_review_denied"
    # An ALERT_ONLY spending limit was reached, for admins and group managers.
    SPENDING_LIMIT_ALERT = "spending_limit_alert"
    # A hosted page that nobody opens will be deleted in a week, for its owner.
    HOSTED_PAGE_EXPIRING = "hosted_page_expiring"
    # An admin handed a hosted page to the user, who owns it now.
    HOSTED_PAGE_HANDED_OVER = "hosted_page_handed_over"
    # An editor published other data requests for a hosted page, for its owner.
    HOSTED_PAGE_REQUESTS_CHANGED = "hosted_page_requests_changed"


class BlobType(str, Enum):
    R2 = "r2"
    S3 = "s3"
    GOOGLE_CLOUD_STORAGE = "google_cloud_storage"
    OCI_STORAGE = "oci_storage"


class QueryHistoryType(str, Enum):
    DISABLED = "disabled"
    ANONYMIZED = "anonymized"
    NORMAL = "normal"


# Special characters for password validation
PASSWORD_SPECIAL_CHARS = "!@#$%^&*()_+-=[]{}|;:,.<>?"


class SessionType(str, Enum):
    CHAT = "Chat"
    SEARCH = "Search"
    SLACK = "Slack"


class QAFeedbackType(str, Enum):
    LIKE = "like"  # User likes the answer, used for metrics
    DISLIKE = "dislike"  # User dislikes the answer, used for metrics
    MIXED = "mixed"  # User likes some answers and dislikes other, used for chat session metrics


class SearchFeedbackType(str, Enum):
    ENDORSE = "endorse"  # boost this document for all future queries
    REJECT = "reject"  # down-boost this document for all future queries
    HIDE = "hide"  # mark this document as untrusted, hide from LLM
    UNHIDE = "unhide"


class MessageType(str, Enum):
    # Using OpenAI standards, Langchain equivalent shown in comment
    # System message is always constructed on the fly, not saved
    SYSTEM = "system"  # SystemMessage
    USER = "user"  # HumanMessage
    ASSISTANT = "assistant"  # AIMessage - Can include tool_calls field for parallel tool calling
    SUMMARY = "summary"
    TOOL_CALL_RESPONSE = "tool_call_response"
    USER_REMINDER = "user_reminder"  # Custom Onyx message type which is translated into a USER message when passed to the LLM
    # Hidden question of an automatic follow-up; its response's first step accepts the results.
    AGENT_RESULTS = "agent_results"


class TokenRateLimitScope(str, Enum):
    """GLOBAL: a workspace pool. USER: the workspace per-user default.
    USER_GROUP: a pool shared by a group's members. USER_GROUP_MEMBER: an
    allowance each member of a group gets on their own."""

    USER = "user"
    USER_GROUP = "user_group"
    GLOBAL = "global"
    USER_GROUP_MEMBER = "user_group_member"


class TokenRateLimitAction(str, Enum):
    """A BLOCK limit stops usage when reached. An ALERT_ONLY limit notifies
    admins, once per period, and usage continues."""

    BLOCK = "BLOCK"
    ALERT_ONLY = "ALERT_ONLY"


class TokenRateLimitPeriod(str, Enum):
    """Fixed UTC calendar windows: the day, the week from Monday, the month."""

    DAILY = "DAILY"
    WEEKLY = "WEEKLY"
    MONTHLY = "MONTHLY"


class FileStoreType(str, Enum):
    S3 = "s3"
    POSTGRES = "postgres"
    GCS = "gcs"
    AZURE = "azure"


# Key in FileRecord.file_metadata naming the chat session that produced a
# generated image (FileOrigin.CHAT_IMAGE_GEN). user_can_access_chat_file gives
# the file to the session's readers. A published file's chat is its
# artifact's (ChatArtifact).
CHAT_SESSION_ID_FILE_METADATA_KEY = "chat_session_id"

# Display name of each image the chat image tool saves. Code interpreter
# outputs share FileOrigin.CHAT_IMAGE_GEN but keep their own file names.
GENERATED_IMAGE_DISPLAY_NAME = "GeneratedImage"


class FileOrigin(str, Enum):
    CHAT_UPLOAD = "chat_upload"
    CHAT_IMAGE_GEN = "chat_image_gen"
    # A file that the model published from its sandbox (artifact_operations).
    CHAT_ARTIFACT = "chat_artifact"
    # A JPEG of a published file's first page (ChatArtifactVersion).
    CHAT_ARTIFACT_THUMBNAIL = "chat_artifact_thumbnail"
    # The PDF of a PowerPoint or Word chat file, for its preview
    # (ChatArtifactVersion.preview_file_id, UserFile.preview_file_id).
    CHAT_FILE_PREVIEW = "chat_file_preview"
    CONNECTOR = "connector"
    CONNECTOR_FILE_UPLOAD = "connector_file_upload"
    CONNECTOR_METADATA = "connector_metadata"
    GENERATED_REPORT = "generated_report"
    INDEXING_CHECKPOINT = "indexing_checkpoint"
    INDEXING_STAGING = "indexing_staging"
    LOG_EXPORT = "log_export"
    PERM_SYNC_CHECKPOINT = "perm_sync_checkpoint"
    PLAINTEXT_CACHE = "plaintext_cache"
    OTHER = "other"
    QUERY_HISTORY_CSV = "query_history_csv"
    SANDBOX_SNAPSHOT = "sandbox_snapshot"
    SKILL_BUNDLE = "skill_bundle"
    USER_FILE = "user_file"
    USER_PROFILE_IMAGE = "user_profile_image"


# Files that a chat produced for its readers: generated images and code
# interpreter outputs, and the files that the model published from its sandbox
# with their thumbnails.
CHAT_OUTPUT_FILE_ORIGINS = frozenset(
    {
        FileOrigin.CHAT_IMAGE_GEN,
        FileOrigin.CHAT_ARTIFACT,
        FileOrigin.CHAT_ARTIFACT_THUMBNAIL,
    }
)
# Chat output files whose chat is their artifact's (ChatArtifact).
CHAT_ARTIFACT_FILE_ORIGINS = frozenset(
    {FileOrigin.CHAT_ARTIFACT, FileOrigin.CHAT_ARTIFACT_THUMBNAIL}
)


class FileType(str, Enum):
    CSV = "text/csv"


class MilestoneRecordType(str, Enum):
    TENANT_CREATED = "tenant_created"
    USER_SIGNED_UP = "user_signed_up"
    VISITED_ADMIN_PAGE = "visited_admin_page"
    CREATED_CONNECTOR = "created_connector"
    CONNECTOR_SUCCEEDED = "connector_succeeded"
    RAN_QUERY = "ran_query"
    USER_MESSAGE_SENT = "user_message_sent"
    MULTIPLE_ASSISTANTS = "multiple_assistants"
    CREATED_ASSISTANT = "created_assistant"
    CREATED_ONYX_BOT = "created_onyx_bot"
    REQUESTED_CONNECTOR = "requested_connector"
    # Playground usage limits (onyx/server/usage_limits.py): one event per
    # refusal, and one the first time a tenant or user is refused in a period.
    USAGE_LIMIT_REFUSED = "usage_limit_refused"
    USAGE_LIMIT_ENTERED = "usage_limit_entered"


class OnyxCeleryQueues:
    # "celery" is the default queue defined by celery and also the queue
    # we are running in the primary worker to run system tasks
    # Tasks running in this queue should be designed specifically to run quickly
    PRIMARY = "celery"

    # Light queue
    VESPA_METADATA_SYNC = "vespa_metadata_sync"
    DOC_PERMISSIONS_UPSERT = "doc_permissions_upsert"
    CONNECTOR_DELETION = "connector_deletion"
    CHECKPOINT_CLEANUP = "checkpoint_cleanup"
    INDEX_ATTEMPT_CLEANUP = "index_attempt_cleanup"
    # Post-reindex old-index deletion (bounded delete_by_query drains; kept off the
    # shared cleanup lanes so a whale drain can't starve connector deletions)
    INDEX_RECLAIM = "index_reclaim"
    # Deletes a playground tenant's data at the end of its trial.
    TENANT_DELETE = "tenant_delete"
    # Heavy queue
    CONNECTOR_PRUNING = "connector_pruning"
    CONNECTOR_DOC_PERMISSIONS_SYNC = "connector_doc_permissions_sync"
    CONNECTOR_EXTERNAL_GROUP_SYNC = "connector_external_group_sync"
    CONNECTOR_HIERARCHY_FETCHING = "connector_hierarchy_fetching"
    CSV_GENERATION = "csv_generation"
    # Manual credential capability check runs; probes may legitimately hang up
    # to their per-check guard, so they live with the long-running work.
    CAPABILITY_CHECKS = "capability_checks"
    # Draft runs for an unsaved connector form. The form waits on them, so they
    # do not share a queue with the long-running perm and group syncs. Draft
    # checks are capped at DRAFT_CHECK_TIMEOUT_SECONDS so they fit the light
    # worker.
    CAPABILITY_CHECKS_DRAFT = "capability_checks_draft"

    # Chat retention (TTL) hard-deletion queue, consumed by the light worker.
    # Kept off the primary "celery" queue so cleanup never starves check_for_indexing.
    CHAT_TTL_DELETION = "chat_ttl_deletion"

    # User file processing queue
    USER_FILE_PROCESSING = "user_file_processing"
    USER_FILE_PROJECT_SYNC = "user_file_project_sync"
    USER_FILE_DELETE = "user_file_delete"
    # Document processing pipeline queue
    DOCPROCESSING = "docprocessing"
    # Stub batches that the conversion stage fetches and parses.
    DOCCONVERSION = "docconversion"
    CONNECTOR_DOC_FETCHING = "connector_doc_fetching"

    # Reindex port queue (heavy PRESENT -> FUTURE re-embed; kept off the
    # docprocessing queue so a migration doesn't starve live indexing)
    PORT = "port"
    # User-file reindex port; runs on the user-file worker with its own budget, so it
    # never competes with the connector port or docprocessing.
    USER_FILE_PORT = "user_file_port"

    # Monitoring queue
    MONITORING = "monitoring"

    # Sandbox processing queue
    SANDBOX = "sandbox"

    # Scheduled tasks queue (Craft scheduled-task executor)
    SCHEDULED_TASKS = "scheduled_tasks"

    # Playground suggested questions, consumed by the light worker. Runs take
    # seconds (a decision call, an LLM call and a few searches), so they stay
    # off the primary queue.
    SUGGESTED_QUESTIONS = "suggested_questions"

    # Chat compaction before the prompt cache expires, consumed by the light
    # worker. A delayed task must start near its countdown, before the cache
    # entry expires, so it does not wait behind document sync.
    CHAT_COMPACTION = "chat_compaction"

    # The daily memory consolidation of each user who chatted that day,
    # consumed by the light worker. Each run is one model call.
    MEMORY_DREAMING = "memory_dreaming"

    # Playground emails, consumed by the light worker, so a slow mail server
    # never holds the monitoring worker that refills the tenant pool.
    PLAYGROUND_EMAILS = "playground_emails"


class OnyxCeleryWorker(StrEnum):
    """A Celery worker, named after its onyx.background.celery.versioned_apps
    module and its celery/configs module."""

    PRIMARY = "primary"
    LIGHT = "light"
    HEAVY = "heavy"
    DOCPROCESSING = "docprocessing"
    DOCCONVERSION = "docconversion"
    DOCFETCHING = "docfetching"
    USER_FILE_PROCESSING = "user_file_processing"
    SCHEDULED_TASKS = "scheduled_tasks"
    MONITORING = "monitoring"


# The queues that each Celery worker consumes. A worker started without -Q
# reads its entry from its config. Each OnyxCeleryQueues value belongs to
# exactly one worker; backend/lint/check_celery_queue_consumers.py enforces
# this and keeps the Helm worker templates equal to this map.
CELERY_WORKER_QUEUES: dict[OnyxCeleryWorker, tuple[str, ...]] = {
    OnyxCeleryWorker.PRIMARY: (OnyxCeleryQueues.PRIMARY,),
    OnyxCeleryWorker.LIGHT: (
        OnyxCeleryQueues.VESPA_METADATA_SYNC,
        OnyxCeleryQueues.CONNECTOR_DELETION,
        OnyxCeleryQueues.DOC_PERMISSIONS_UPSERT,
        OnyxCeleryQueues.CHECKPOINT_CLEANUP,
        OnyxCeleryQueues.INDEX_ATTEMPT_CLEANUP,
        OnyxCeleryQueues.INDEX_RECLAIM,
        OnyxCeleryQueues.TENANT_DELETE,
        OnyxCeleryQueues.CHAT_TTL_DELETION,
        OnyxCeleryQueues.CAPABILITY_CHECKS_DRAFT,
        OnyxCeleryQueues.SUGGESTED_QUESTIONS,
        OnyxCeleryQueues.CHAT_COMPACTION,
        OnyxCeleryQueues.MEMORY_DREAMING,
        OnyxCeleryQueues.PLAYGROUND_EMAILS,
    ),
    OnyxCeleryWorker.HEAVY: (
        OnyxCeleryQueues.CONNECTOR_PRUNING,
        OnyxCeleryQueues.CONNECTOR_DOC_PERMISSIONS_SYNC,
        OnyxCeleryQueues.CONNECTOR_EXTERNAL_GROUP_SYNC,
        OnyxCeleryQueues.CSV_GENERATION,
        OnyxCeleryQueues.SANDBOX,
        OnyxCeleryQueues.CONNECTOR_HIERARCHY_FETCHING,
        OnyxCeleryQueues.CAPABILITY_CHECKS,
    ),
    OnyxCeleryWorker.DOCPROCESSING: (
        OnyxCeleryQueues.DOCPROCESSING,
        OnyxCeleryQueues.PORT,
    ),
    OnyxCeleryWorker.DOCCONVERSION: (OnyxCeleryQueues.DOCCONVERSION,),
    OnyxCeleryWorker.DOCFETCHING: (OnyxCeleryQueues.CONNECTOR_DOC_FETCHING,),
    OnyxCeleryWorker.USER_FILE_PROCESSING: (
        OnyxCeleryQueues.USER_FILE_PROCESSING,
        OnyxCeleryQueues.USER_FILE_PROJECT_SYNC,
        OnyxCeleryQueues.USER_FILE_DELETE,
        OnyxCeleryQueues.USER_FILE_PORT,
    ),
    OnyxCeleryWorker.SCHEDULED_TASKS: (OnyxCeleryQueues.SCHEDULED_TASKS,),
    OnyxCeleryWorker.MONITORING: (OnyxCeleryQueues.MONITORING,),
}


class OnyxRedisLocks:
    PRIMARY_WORKER = "da_lock:primary_worker"
    CHECK_VESPA_SYNC_BEAT_LOCK = "da_lock:check_vespa_sync_beat"
    CHECK_CONNECTOR_DELETION_BEAT_LOCK = "da_lock:check_connector_deletion_beat"
    CHECK_PRUNE_BEAT_LOCK = "da_lock:check_prune_beat"
    CHECK_HIERARCHY_FETCHING_BEAT_LOCK = "da_lock:check_hierarchy_fetching_beat"
    CHECK_INDEXING_BEAT_LOCK = "da_lock:check_indexing_beat"
    CHECK_PORT_BEAT_LOCK = "da_lock:check_port_beat"
    CHECK_CHECKPOINT_CLEANUP_BEAT_LOCK = "da_lock:check_checkpoint_cleanup_beat"
    CHECK_INDEX_ATTEMPT_CLEANUP_BEAT_LOCK = "da_lock:check_index_attempt_cleanup_beat"
    CHECK_OLD_INDEX_RECLAIM_BEAT_LOCK = "da_lock:check_old_index_reclaim_beat"
    OLD_INDEX_RECLAIM_LOCK_PREFIX = "da_lock:old_index_reclaim"
    # Both live in the cloud namespace: the delete empties the tenant's own.
    TENANT_DELETE_LOCK_PREFIX = "da_lock:tenant_delete"
    TENANT_SCHEMA_DROP_LOCK = "da_lock:tenant_schema_drop"
    CHECK_CONNECTOR_DOC_PERMISSIONS_SYNC_BEAT_LOCK = (
        "da_lock:check_connector_doc_permissions_sync_beat"
    )
    CHECK_CONNECTOR_EXTERNAL_GROUP_SYNC_BEAT_LOCK = (
        "da_lock:check_connector_external_group_sync_beat"
    )
    CC_PAIR_IDS_BACKFILL_LOCK = "da_lock:cc_pair_ids_backfill"
    TABULAR_RECHUNK_LOCK = "da_lock:tabular_rechunk"
    OPENSEARCH_VERIFY_INDEX_LOCK_PREFIX = "da_lock:opensearch_verify_index"

    SECURITY_SETTINGS = "da_lock:security_settings"

    # In-flight marker: set while a chat-TTL cleanup chain is active (spanning
    # its chained tasks) so the beat won't start a second chain per tenant.
    CHAT_TTL_CHAIN_ACTIVE = "da_lock:chat_ttl_chain_active"
    CHECK_AVAILABLE_TENANTS_LOCK = "da_lock:check_available_tenants"
    CLOUD_PRE_PROVISION_TENANT_LOCK = "da_lock:pre_provision_tenant"
    PLAYGROUND_SIGNUPS_OPEN_EMAIL_LOCK = "da_lock:playground_signups_open_email"

    PRUNING_LOCK_PREFIX = "da_lock:pruning"
    ORPHAN_TAG_SWEEP_LOCK = "da_lock:orphan_tag_sweep"
    INDEXING_METADATA_PREFIX = "da_metadata:indexing"

    SLACK_BOT_LOCK = "da_lock:slack_bot"
    SLACK_BOT_HEARTBEAT_PREFIX = "da_heartbeat:slack_bot"
    ANONYMOUS_USER_ENABLED = "anonymous_user_enabled"

    CLOUD_BEAT_TASK_GENERATOR_LOCK = "da_lock:cloud_beat_task_generator"
    CLOUD_CHECK_ALEMBIC_BEAT_LOCK = "da_lock:cloud_check_alembic"

    # User file processing
    USER_FILE_PROCESSING_BEAT_LOCK = "da_lock:check_user_file_processing_beat"
    USER_FILE_PROCESSING_LOCK_PREFIX = "da_lock:user_file_processing"
    # Short-lived key set when a task is enqueued; cleared when the worker picks it up.
    # Prevents the beat from re-enqueuing the same file while a task is already queued.
    USER_FILE_QUEUED_PREFIX = "da_lock:user_file_queued"
    USER_FILE_PROJECT_SYNC_BEAT_LOCK = "da_lock:check_user_file_project_sync_beat"
    USER_FILE_PROJECT_SYNC_LOCK_PREFIX = "da_lock:user_file_project_sync"
    USER_FILE_PROJECT_SYNC_QUEUED_PREFIX = "da_lock:user_file_project_sync_queued"
    USER_FILE_DELETE_BEAT_LOCK = "da_lock:check_user_file_delete_beat"
    INCOGNITO_FILE_CLEANUP_BEAT_LOCK = "da_lock:check_incognito_file_cleanup_beat"
    STAGED_CONNECTOR_FILE_CLEANUP_BEAT_LOCK = (
        "da_lock:check_staged_connector_file_cleanup_beat"
    )
    USER_FILE_DELETE_LOCK_PREFIX = "da_lock:user_file_delete"
    # Short-lived key set when a delete task is enqueued; cleared when the worker picks it up.
    # Prevents the beat from re-enqueuing the same file while a delete task is already queued.
    USER_FILE_DELETE_QUEUED_PREFIX = "da_lock:user_file_delete_queued"

    # Published file indexing: the beat's lock, each artifact's lock while a
    # task indexes it, and the key that a queued task holds until a worker
    # takes it.
    CHAT_ARTIFACT_INDEXING_BEAT_LOCK = "da_lock:check_chat_artifact_indexing_beat"
    CHAT_ARTIFACT_INDEXING_LOCK_PREFIX = "da_lock:chat_artifact_indexing"
    CHAT_ARTIFACT_INDEXING_QUEUED_PREFIX = "da_lock:chat_artifact_indexing_queued"

    # Release notes
    RELEASE_NOTES_FETCH_LOCK = "da_lock:release_notes_fetch"


class OnyxRedisSignals:
    BLOCK_VALIDATE_INDEXING_FENCES = "signal:block_validate_indexing_fences"
    BLOCK_PRUNING = "signal:block_pruning"
    # Set by a sweep that skipped because another one held the lock.
    ORPHAN_TAG_SWEEP_PENDING = "signal:orphan_tag_sweep_pending"
    BLOCK_VALIDATE_PRUNING_FENCES = "signal:block_validate_pruning_fences"
    BLOCK_BUILD_FENCE_LOOKUP_TABLE = "signal:block_build_fence_lookup_table"
    BLOCK_VALIDATE_CONNECTOR_DELETION_FENCES = (
        "signal:block_validate_connector_deletion_fences"
    )


class OnyxRedisConstants:
    ACTIVE_FENCES = "active_fences"


class OnyxCeleryPriority(int, Enum):
    HIGHEST = 0
    HIGH = auto()
    MEDIUM = auto()
    LOW = auto()
    LOWEST = auto()


# a prefix used to distinguish system wide tasks in the cloud
ONYX_CLOUD_CELERY_TASK_PREFIX = "cloud"

# the tenant id we use for system level redis operations
ONYX_CLOUD_TENANT_ID = "cloud"

# the redis namespace for runtime variables
ONYX_CLOUD_REDIS_RUNTIME = "runtime"
CLOUD_BUILD_FENCE_LOOKUP_TABLE_INTERVAL_DEFAULT = 600


class OnyxCeleryTask:
    DEFAULT = "celery"

    CLOUD_BEAT_TASK_GENERATOR = f"{ONYX_CLOUD_CELERY_TASK_PREFIX}_generate_beat_tasks"
    CLOUD_MONITOR_ALEMBIC = f"{ONYX_CLOUD_CELERY_TASK_PREFIX}_monitor_alembic"
    CLOUD_MONITOR_CELERY_QUEUES = (
        f"{ONYX_CLOUD_CELERY_TASK_PREFIX}_monitor_celery_queues"
    )
    CLOUD_CHECK_AVAILABLE_TENANTS = (
        f"{ONYX_CLOUD_CELERY_TASK_PREFIX}_check_available_tenants"
    )
    CLOUD_DECOMMISSION_TENANT = f"{ONYX_CLOUD_CELERY_TASK_PREFIX}_decommission_tenant"
    CLOUD_MONITOR_CELERY_PIDBOX = (
        f"{ONYX_CLOUD_CELERY_TASK_PREFIX}_monitor_celery_pidbox"
    )
    CLOUD_PLAYGROUND_TELL_REFUSED_SIGNUPS = (
        f"{ONYX_CLOUD_CELERY_TASK_PREFIX}_playground_tell_refused_signups"
    )

    CHECK_FOR_CONNECTOR_DELETION = "check_for_connector_deletion_task"
    CHECK_FOR_VESPA_SYNC_TASK = "check_for_vespa_sync_task"
    CHECK_FOR_INDEXING = "check_for_indexing"
    CHECK_FOR_PRUNING = "check_for_pruning"
    CHECK_FOR_HIERARCHY_FETCHING = "check_for_hierarchy_fetching"
    CHECK_FOR_DOC_PERMISSIONS_SYNC = "check_for_doc_permissions_sync"
    CHECK_FOR_EXTERNAL_GROUP_SYNC = "check_for_external_group_sync"
    CHECK_FOR_AUTO_LLM_UPDATE = "check_for_auto_llm_update"

    # User file processing
    CHECK_FOR_USER_FILE_PROCESSING = "check_for_user_file_processing"
    PROCESS_SINGLE_USER_FILE = "process_single_user_file"
    CHECK_FOR_USER_FILE_PROJECT_SYNC = "check_for_user_file_project_sync"
    PROCESS_SINGLE_USER_FILE_PROJECT_SYNC = "process_single_user_file_project_sync"
    CHECK_FOR_USER_FILE_DELETE = "check_for_user_file_delete"
    DELETE_SINGLE_USER_FILE = "delete_single_user_file"
    CHECK_FOR_INCOGNITO_FILE_CLEANUP = "check_for_incognito_file_cleanup"

    # Chat compaction before the prompt cache expires
    COMPACT_CHAT_BEFORE_CACHE_EXPIRY = "compact_chat_before_cache_expiry"

    # Daily memory consolidation ("dreaming")
    CHECK_FOR_MEMORY_DREAMING = "check_for_memory_dreaming"
    DREAM_USER_MEMORY = "dream_user_memory"

    # Playground suggested questions
    GENERATE_SUGGESTED_QUESTIONS_POOL = "generate_suggested_questions_pool"
    GENERATE_SUGGESTED_QUESTIONS_FOR_USER = "generate_suggested_questions_for_user"

    # Playground emails
    PLAYGROUND_SEND_DUE_EMAIL = "playground_send_due_email"

    # Published file indexing
    CHECK_FOR_CHAT_ARTIFACT_INDEXING = "check_for_chat_artifact_indexing"
    PROCESS_SINGLE_CHAT_ARTIFACT = "process_single_chat_artifact"

    # Targeted reindex
    TARGETED_REINDEX_TASK = "targeted_reindex_task"

    # Reindex port (PRESENT -> FUTURE chunk copy)
    RUN_PORT_ATTEMPT = "run_port_attempt"
    RUN_USER_FILE_PORT_ATTEMPT = "run_user_file_port_attempt"
    CHECK_FOR_PORT = "check_for_port"
    WARM_INDEX_BEFORE_SWAP = "warm_index_before_swap"

    # Connector checkpoint cleanup
    CHECK_FOR_CHECKPOINT_CLEANUP = "check_for_checkpoint_cleanup"
    CLEANUP_CHECKPOINT = "cleanup_checkpoint"

    # Connector index attempt cleanup
    CHECK_FOR_INDEX_ATTEMPT_CLEANUP = "check_for_index_attempt_cleanup"
    CLEANUP_INDEX_ATTEMPT = "cleanup_index_attempt"

    CLEANUP_OAUTH_PROVIDER_GRANTS = "cleanup_oauth_provider_grants"
    CHECK_FOR_UNWRITTEN_API_ACTIONS = "check_for_unwritten_api_actions"
    CLEANUP_OAUTH_PROVIDER_CLIENTS = "cleanup_oauth_provider_clients"

    # Old-index reclamation (post-reindex deletion of the now-PAST index)
    CHECK_FOR_OLD_INDEX_RECLAIM = "check_for_old_index_reclaim"
    RUN_OLD_INDEX_RECLAIM = "run_old_index_reclaim"
    DELETE_TENANT_DATA = "delete_tenant_data"

    MONITOR_CELERY_QUEUES = "monitor_celery_queues"
    MONITOR_OPENSEARCH_RESOURCES = "monitor_opensearch_resources"
    MONITOR_PROCESS_MEMORY = "monitor_process_memory"
    CELERY_BEAT_HEARTBEAT = "celery_beat_heartbeat"
    COLLECT_FLEET_TELEMETRY = "collect_fleet_telemetry"

    CONNECTOR_PERMISSION_SYNC_GENERATOR_TASK = (
        "connector_permission_sync_generator_task"
    )
    UPDATE_EXTERNAL_DOCUMENT_PERMISSIONS_TASK = (
        "update_external_document_permissions_task"
    )
    CONNECTOR_EXTERNAL_GROUP_SYNC_GENERATOR_TASK = (
        "connector_external_group_sync_generator_task"
    )

    # New split indexing tasks
    CONNECTOR_DOC_FETCHING_TASK = "connector_doc_fetching_task"
    DOCPROCESSING_TASK = "docprocessing_task"
    DOCCONVERSION_TASK = "docconversion_task"

    CONNECTOR_PRUNING_GENERATOR_TASK = "connector_pruning_generator_task"
    CONNECTOR_HIERARCHY_FETCHING_TASK = "connector_hierarchy_fetching_task"
    DOCUMENT_BY_CC_PAIR_CLEANUP_TASK = "document_by_cc_pair_cleanup_task"
    DOCUMENT_BATCH_BY_CC_PAIR_CLEANUP_TASK = "document_batch_by_cc_pair_cleanup_task"
    DOCUMENT_INDEX_METADATA_SYNC_TASK = "document_index_metadata_sync_task"

    # Personal index: a re-check found REVOKED; check again, then clean up
    PERSONAL_INDEX_REVOKE_DOCUMENTS = "personal_index_revoke_documents"
    PERSONAL_INDEX_REVOKE_NODES = "personal_index_revoke_nodes"

    # Credential capability checks (granular runs of the registered checks)
    RUN_CAPABILITY_CHECKS = "run_capability_checks"
    RUN_DRAFT_CAPABILITY_CHECKS = "run_draft_capability_checks"
    CHECK_FOR_STALE_CAPABILITY_RUNS = "check_for_stale_capability_runs"
    CHECK_FOR_SCHEDULED_CAPABILITY_CHECKS = "check_for_scheduled_capability_checks"

    # Draft credentials of connector forms that were never submitted
    CLEANUP_STALE_DRAFT_CREDENTIALS = "cleanup_stale_draft_credentials"
    CLEANUP_OLD_CAPABILITY_CHECK_RUNS = "cleanup_old_capability_check_runs"

    # Hosted pages that no person opened for the retention period
    CHECK_FOR_UNUSED_HOSTED_PAGES = "check_for_unused_hosted_pages"

    # Files uploaded for a connector edit that no applied plan claimed
    CHECK_FOR_STAGED_CONNECTOR_FILE_CLEANUP = "check_for_staged_connector_file_cleanup"

    # chat retention
    CHECK_TTL_MANAGEMENT_TASK = "check_ttl_management_task"
    PERFORM_TTL_MANAGEMENT_TASK = "perform_ttl_management_task"

    GENERATE_USAGE_REPORT_TASK = "generate_usage_report_task"

    # cloud SSO: re-resolve verified domains' DNS proof and re-project routing
    REVALIDATE_SSO_DOMAINS_TASK = "revalidate_sso_domains_task"

    EVAL_RUN_TASK = "eval_run_task"
    SCHEDULED_EVAL_TASK = "scheduled_eval_task"

    EXPORT_QUERY_HISTORY_TASK = "export_query_history_task"
    EXPORT_QUERY_HISTORY_CLEANUP_TASK = "export_query_history_cleanup_task"

    # Admin log export
    EXPORT_LOGS_COLLECT_TASK = "export_logs_collect_task"
    EXPORT_LOGS_CLEANUP_TASK = "export_logs_cleanup_task"

    # Hook execution log retention
    HOOK_EXECUTION_LOG_CLEANUP_TASK = "hook_execution_log_cleanup_task"

    # License expiry monitoring and renewal
    CHECK_LICENSE_EXPIRY_NOTIFICATIONS = "check_license_expiry_notifications"
    RECLAIM_LICENSE = "reclaim_license"

    # Sandbox cleanup
    PURGE_EXPIRED_HARNESS_SESSIONS = "purge_expired_harness_sessions"
    SWEEP_HARNESS_CONTAINERS = "sweep_harness_containers"
    STOP_IDLE_HARNESS_CONTAINER = "stop_idle_harness_container"
    SCALE_SANDBOX_FC_NODE_DEMAND = "scale_sandbox_fc_node_demand"
    SYNC_MARKETPLACE = "sync_marketplace"
    SYNC_DUE_MARKETPLACES = "sync_due_marketplaces"

    # Scheduled tasks (Craft)
    SCHEDULED_TASKS_DISPATCH_DUE = "scheduled_tasks_dispatch_due"
    SCHEDULED_TASKS_RUN = "scheduled_tasks_run"
    SCHEDULED_TASKS_CLEANUP_STUCK = "scheduled_tasks_cleanup_stuck"

    BACKFILL_CC_PAIR_IDS_TASK = "backfill_cc_pair_ids_task"

    TABULAR_RECHUNK_TASK = "tabular_rechunk_task"


# this needs to correspond to the matching entry in supervisord
ONYX_CELERY_BEAT_HEARTBEAT_KEY = "onyx:celery:beat:heartbeat"

REDIS_SOCKET_KEEPALIVE_OPTIONS = {}
REDIS_SOCKET_KEEPALIVE_OPTIONS[socket.TCP_KEEPINTVL] = 15
REDIS_SOCKET_KEEPALIVE_OPTIONS[socket.TCP_KEEPCNT] = 3

# TCP_KEEPALIVE only exists on Darwin and TCP_KEEPIDLE only exists on Linux/BSD.
# getattr keeps both branches type-checkable on either platform; any per-line
# ty suppression (scoped or bare) would itself be flagged as unused on the
# platform where the attribute actually resolves, since ty analyzes one
# platform at a time and can't model cross-platform conditional unused-ignores.
if platform.system() == "Darwin":
    REDIS_SOCKET_KEEPALIVE_OPTIONS[getattr(socket, "TCP_KEEPALIVE")] = 60  # noqa: B009  # ods: ignore[getattr]
else:
    REDIS_SOCKET_KEEPALIVE_OPTIONS[getattr(socket, "TCP_KEEPIDLE")] = 60  # noqa: B009  # ods: ignore[getattr]


NUM_DAYS_TO_KEEP_CHECKPOINTS = 7
# checkpoints are queried based on index attempts, so we need to keep index attempts for one more day
NUM_DAYS_TO_KEEP_INDEX_ATTEMPTS = NUM_DAYS_TO_KEEP_CHECKPOINTS + 1

# TODO: this should be stored likely in database
DocumentSourceDescription: dict[DocumentSource, str] = {
    DocumentSource.INGESTION_API: "Documents ingested via API",
    DocumentSource.SLACK: "Team messages and channel discussions",
    DocumentSource.WEB: "Indexed web pages",
    DocumentSource.GOOGLE_DRIVE: "Documents, spreadsheets, and presentations",
    DocumentSource.GMAIL: "Email conversations and threads",
    DocumentSource.GITHUB: "Pull requests, issues, and code reviews",
    DocumentSource.GITBOOK: "Documentation and knowledge base pages",
    DocumentSource.GITLAB: "Merge requests, issues, and code",
    DocumentSource.BITBUCKET: "Pull requests, issues, and code",
    DocumentSource.GURU: "Knowledge cards and collections",
    DocumentSource.BOOKSTACK: "Documentation and knowledge base pages",
    DocumentSource.OUTLINE: "Documentation and knowledge base pages",
    DocumentSource.CONFLUENCE: "Wiki pages, spaces, and documentation",
    DocumentSource.JIRA: "Issues, tickets, and project tracking",
    DocumentSource.SLAB: "Documentation and knowledge base pages",
    DocumentSource.PRODUCTBOARD: "Product management boards and insights",
    DocumentSource.FILE: "Uploaded files",
    DocumentSource.CANVAS: "Courses, pages, and assignments",
    DocumentSource.CODA: "Documents, tables, and team workspace pages",
    DocumentSource.NOTION: "Documentation, notes, and project pages",
    DocumentSource.ZULIP: "Chat messages and topic discussions",
    DocumentSource.LINEAR: "Engineering and product tickets",
    DocumentSource.HUBSPOT: "CRM data, contacts, and deals",
    DocumentSource.DOCUMENT360: "Knowledge base articles and documentation",
    DocumentSource.GONG: "Sales call recordings and transcripts",
    DocumentSource.GOOGLE_SITES: "Website pages and content",
    DocumentSource.ZENDESK: "Support tickets and help articles",
    DocumentSource.LOOPIO: "RFP responses and content library",
    DocumentSource.BOX: "Cloud-stored files and folders",
    DocumentSource.DROPBOX: "Cloud-stored files and folders",
    DocumentSource.SHAREPOINT: "Documents and team sites",
    DocumentSource.ONEDRIVE: "Files and folders from Microsoft 365 OneDrive",
    DocumentSource.TEAMS: "Chat messages and channels",
    DocumentSource.OUTLOOK: "Email conversations and calendar events from Microsoft 365 mailboxes",
    DocumentSource.SALESFORCE: "Sales data, accounts, and opportunities",
    DocumentSource.DISCOURSE: "Community forums and discussions",
    DocumentSource.AXERO: "Employee engagement and intranet content",
    DocumentSource.CLICKUP: "Tasks and project management",
    DocumentSource.MEDIAWIKI: "Wiki pages and articles",
    DocumentSource.WIKIPEDIA: "Encyclopedia articles",
    DocumentSource.ASANA: "Tasks and project management",
    DocumentSource.S3: "Cloud-stored files and objects",
    DocumentSource.R2: "Cloud-stored files and objects",
    DocumentSource.GOOGLE_CLOUD_STORAGE: "Cloud-stored files and objects",
    DocumentSource.OCI_STORAGE: "Cloud-stored files and objects",
    DocumentSource.XENFORO: "Forum threads and discussions",
    DocumentSource.DISCORD: "Chat messages and server discussions",
    DocumentSource.FRESHDESK: "Support tickets and customer queries",
    DocumentSource.FIREFLIES: "Meeting transcripts and recordings",
    DocumentSource.ZOOM: "Meeting and webinar transcripts and recordings",
    DocumentSource.EGNYTE: "Cloud-stored files and documents",
    DocumentSource.AIRTABLE: "Structured data and records",
    DocumentSource.HIGHSPOT: "Sales enablement content and pitches",
    DocumentSource.DRUPAL_WIKI: "Knowledge base pages and content",
    DocumentSource.IMAP: "Email messages and threads",
    DocumentSource.TESTRAIL: "Test cases and QA management",
    DocumentSource.BRAINTRUST: "LLM eval experiments, datasets, and prompts",
    DocumentSource.LUMAPPS: "Intranet pages, news, and content",
    DocumentSource.YOUTRACK: "Issues and project tracking",
    DocumentSource.AZURE_DATALAKE: "Files in Azure Data Lake Storage containers",
    DocumentSource.SMB: "Files on Windows file shares (SMB)",
    DocumentSource.DEALCLOUD: "Deals, companies, contacts, and CRM records",
    DocumentSource.JIRA_SERVICE_MANAGEMENT: (
        "Service desk tickets, customer requests, and SLA updates"
    ),
}

# Prefix of the file id of a query-history report in the file store.
QUERY_REPORT_NAME_PREFIX = "query-history"
# Prefix of the task name of a query-history export.
QUERY_HISTORY_TASK_NAME_PREFIX = OnyxCeleryTask.EXPORT_QUERY_HISTORY_TASK


# Values of settings in app_configs.py.
class AuthBackend(str, Enum):
    REDIS = "redis"
    POSTGRES = "postgres"
    JWT = "jwt"


class CacheBackendType(str, Enum):
    REDIS = "redis"
    POSTGRES = "postgres"


class OpenSearchAuthMethod(str, Enum):
    """Authentication method for connecting to OpenSearch.

    BASIC uses HTTP basic auth (username/password); the only option for
    self-hosted / docker-compose OpenSearch. IAM uses AWS SigV4 request signing
    and is only valid against an AWS managed domain whose fine-grained access
    control master is an IAM ARN.
    """

    BASIC = "basic"
    IAM = "iam"


class HtmlBasedConnectorTransformLinksStrategy(str, Enum):
    # remove links entirely
    STRIP = "strip"
    # turn HTML links into markdown links
    MARKDOWN = "markdown"
