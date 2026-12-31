from __future__ import annotations

from enum import Enum as PyEnum
from typing import ClassVar, Literal


class AccountType(str, PyEnum):
    """
    What kind of account this is — determines whether the user
    enters the group-based permission system.

    STANDARD + SERVICE_ACCOUNT → participate in group system
    BOT, EXT_PERM_USER, ANONYMOUS → fixed behavior
    """

    STANDARD = "STANDARD"
    BOT = "BOT"
    EXT_PERM_USER = "EXT_PERM_USER"
    SERVICE_ACCOUNT = "SERVICE_ACCOUNT"
    ANONYMOUS = "ANONYMOUS"

    def is_web_login(self) -> bool:
        """Whether this account type supports interactive web login."""
        return self not in (
            AccountType.BOT,
            AccountType.EXT_PERM_USER,
        )

    def allows_password_login(self) -> bool:
        """Whether this account type may sign in or reset with a password.

        Service accounts authenticate only with their API key."""
        return self.is_web_login() and self not in (
            AccountType.SERVICE_ACCOUNT,
            AccountType.ANONYMOUS,
        )


class GrantSource(str, PyEnum):
    """How a permission grant was created."""

    USER = "USER"
    SCIM = "SCIM"
    SYSTEM = "SYSTEM"


class IndexingStatus(str, PyEnum):
    NOT_STARTED = "not_started"
    IN_PROGRESS = "in_progress"
    SUCCESS = "success"
    CANCELED = "canceled"
    INTERRUPTED = "interrupted"
    FAILED = "failed"
    COMPLETED_WITH_ERRORS = "completed_with_errors"

    def is_terminal(self) -> bool:
        terminal_states = {
            IndexingStatus.SUCCESS,
            IndexingStatus.COMPLETED_WITH_ERRORS,
            IndexingStatus.CANCELED,
            IndexingStatus.INTERRUPTED,
            IndexingStatus.FAILED,
        }
        return self in terminal_states

    def should_reuse_checkpoint(self) -> bool:
        # Terminal states where the crawl stopped before finishing, so the next
        # attempt continues from the saved checkpoint and poll window instead of
        # restarting. SUCCESS / COMPLETED_WITH_ERRORS finished, so they start fresh.
        return self in {
            IndexingStatus.FAILED,
            IndexingStatus.CANCELED,
            IndexingStatus.INTERRUPTED,
        }

    def is_successful(self) -> bool:
        return (
            self == IndexingStatus.SUCCESS
            or self == IndexingStatus.COMPLETED_WITH_ERRORS
        )


class NotificationSeverity(str, PyEnum):
    """How loud a notification renders: INFO stays in the bell popover,
    WARNING and ERROR also surface in the banner queue. Declared in
    ascending loudness."""

    INFO = "info"
    WARNING = "warning"
    ERROR = "error"


class ConnectorSyncState(str, PyEnum):
    """Health of a connector's doc permission sync or external group sync."""

    SYNCING = "syncing"
    FAILED_TRANSIENT = "failed_transient"
    FAILED_ESCALATED = "failed_escalated"


class PermissionSyncStatus(str, PyEnum):
    """Status enum for permission sync attempts"""

    NOT_STARTED = "not_started"
    IN_PROGRESS = "in_progress"
    SUCCESS = "success"
    CANCELED = "canceled"
    FAILED = "failed"
    COMPLETED_WITH_ERRORS = "completed_with_errors"

    def is_terminal(self) -> bool:
        terminal_states = {
            PermissionSyncStatus.SUCCESS,
            PermissionSyncStatus.COMPLETED_WITH_ERRORS,
            PermissionSyncStatus.CANCELED,
            PermissionSyncStatus.FAILED,
        }
        return self in terminal_states

    def is_successful(self) -> bool:
        return (
            self == PermissionSyncStatus.SUCCESS
            or self == PermissionSyncStatus.COMPLETED_WITH_ERRORS
        )


class CCPairRunKind(str, PyEnum):
    """A kind of run in a pair's run history."""

    INDEXING = "indexing"
    DOC_PERMISSION_SYNC = "doc_permission_sync"
    GROUP_SYNC = "group_sync"
    PRUNING = "pruning"
    CHECKS = "checks"


class CCPairRunStatusGroup(str, PyEnum):
    """How the run history buckets the attempt statuses of every kind."""

    RUNNING = "running"
    SCHEDULED = "scheduled"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELED = "canceled"


class CCPairRunErrors(str, PyEnum):
    """Runs by their document errors: some still open, all of them resolved,
    or none at all."""

    UNRESOLVED = "unresolved"
    RESOLVED = "resolved"
    NONE = "none"


class IndexAttemptErrorResolvedReason(str, PyEnum):
    """How an index attempt error closed."""

    RETRY = "retry"
    # A later run indexed the document or closed the pair's entity errors
    # clean, or a later run other than a Retry failed the document again.
    LATER_RUN = "later_run"
    # An admin resolved it. ``is_resolved`` stays false, since the poll cursor
    # and Retry read it and still treat the error as open.
    WITHOUT_RETRY = "without_retry"


class IndexAttemptErrorOrder(str, PyEnum):
    """How a pair's errors list orders its rows."""

    # Newest first.
    TIME = "time"
    # Open, then resolved without retry, then closed by a run, a Retry or a
    # legacy resolve, each newest first.
    STATE = "state"


class SyncEntityKind(str, PyEnum):
    """What a permission sync failed to read: a user or a group."""

    USER = "user"
    GROUP = "group"


class SyncAttemptErrorResolvedReason(str, PyEnum):
    """How a sync attempt error closed."""

    WITHOUT_RETRY = "without_retry"


class PortAttemptStatus(str, PyEnum):
    NOT_STARTED = "NOT_STARTED"
    IN_PROGRESS = "IN_PROGRESS"
    SUCCESS = "SUCCESS"
    FAILED = "FAILED"
    CANCELED = "CANCELED"
    # Auto-parked failing unit; non-terminal + non-settled so it blocks the swap until
    # the operator resumes or skips.
    PAUSED = "PAUSED"

    def is_terminal(self) -> bool:
        return self in {
            PortAttemptStatus.SUCCESS,
            PortAttemptStatus.FAILED,
            PortAttemptStatus.CANCELED,
        }

    def is_successful(self) -> bool:
        return self == PortAttemptStatus.SUCCESS

    def is_resting(self) -> bool:
        # terminal + PAUSED: the owning task must stop, else a stall-failed-then-paused
        # worker could drive a paused attempt back to SUCCESS
        return self.is_terminal() or self == PortAttemptStatus.PAUSED


class IndexingMode(str, PyEnum):
    UPDATE = "update"
    REINDEX = "reindex"


class ProcessingMode(str, PyEnum):
    """Determines how documents are processed after fetching."""

    REGULAR = "REGULAR"  # Full pipeline: chunk → embed → index
    FILE_SYSTEM = "FILE_SYSTEM"  # Deprecated: bypasses indexing, not searchable
    RAW_BINARY = "RAW_BINARY"  # Write raw binary to S3 (no text extraction)


class SyncType(str, PyEnum):
    DOCUMENT_SET = "document_set"
    USER_GROUP = "user_group"
    CONNECTOR_DELETION = "connector_deletion"
    PRUNING = "pruning"  # not really a sync, but close enough
    EXTERNAL_PERMISSIONS = "external_permissions"
    EXTERNAL_GROUP = "external_group"

    def __str__(self) -> str:
        return self.value


class SyncStatus(str, PyEnum):
    IN_PROGRESS = "in_progress"
    SUCCESS = "success"
    FAILED = "failed"
    CANCELED = "canceled"

    def is_terminal(self) -> bool:
        terminal_states = {
            SyncStatus.SUCCESS,
            SyncStatus.FAILED,
        }
        return self in terminal_states


class MCPAuthenticationType(str, PyEnum):
    NONE = "NONE"
    API_TOKEN = "API_TOKEN"
    OAUTH = "OAUTH"
    PT_OAUTH = "PT_OAUTH"  # Pass-Through OAuth


class MCPOAuthProviderMode(str, PyEnum):
    AUTO_DISCOVERY = "AUTO_DISCOVERY"
    KNOWN_PROVIDER = "KNOWN_PROVIDER"


class MCPTransport(str, PyEnum):
    """MCP transport types"""

    STDIO = "STDIO"  # TODO: currently unsupported, need to add a user guide for setup
    SSE = "SSE"  # Server-Sent Events (deprecated but still used)
    STREAMABLE_HTTP = "STREAMABLE_HTTP"  # Modern HTTP streaming


class MCPAuthenticationPerformer(str, PyEnum):
    ADMIN = "ADMIN"
    PER_USER = "PER_USER"


class MCPServerStatus(str, PyEnum):
    CREATED = "CREATED"  # Server created, needs auth configuration
    AWAITING_AUTH = "AWAITING_AUTH"  # Auth configured, pending user authentication
    FETCHING_TOOLS = "FETCHING_TOOLS"  # Auth complete, fetching tools
    CONNECTED = "CONNECTED"  # Fully configured and connected
    DISCONNECTED = "DISCONNECTED"  # Server disconnected, but not deleted


class TaskStatus(str, PyEnum):
    PENDING = "PENDING"
    STARTED = "STARTED"
    SUCCESS = "SUCCESS"
    FAILURE = "FAILURE"


class IndexModelStatus(str, PyEnum):
    PAST = "PAST"
    PRESENT = "PRESENT"
    FUTURE = "FUTURE"

    def is_current(self) -> bool:
        return self == IndexModelStatus.PRESENT

    def is_future(self) -> bool:
        return self == IndexModelStatus.FUTURE


class IndexReclaimStatus(str, PyEnum):
    """Lifecycle of reclaiming a now-PAST index's data after a reindex-port.

    PENDING: consented at reindex submit; waiting for the swap + port to drain.
    SOAKING: the old index stopped being read; waiting out the retention window.
    DELETING: deleting the old index's data (loops until count-verified empty).
    RECLAIMED: terminal success — the old index's data is gone; the PAST row is kept
        (not deleted) as the durable record that this index was reclaimed. Some rows
        hold a shorter value for it; see IndexReclaimStatusType.
    BLOCKED: parked after repeated failures; alerted, needs operator/cooldown revival.
    """

    PENDING = "PENDING"
    SOAKING = "SOAKING"
    DELETING = "DELETING"
    RECLAIMED = "RECLAIMED"
    BLOCKED = "BLOCKED"


class ChatSessionSharedStatus(str, PyEnum):
    PUBLIC = "public"
    PRIVATE = "private"


class ConnectorCredentialPairStatus(str, PyEnum):
    SCHEDULED = "SCHEDULED"
    INITIAL_INDEXING = "INITIAL_INDEXING"
    ACTIVE = "ACTIVE"
    PAUSED = "PAUSED"
    DELETING = "DELETING"
    INVALID = "INVALID"

    @classmethod
    def active_statuses(cls) -> list["ConnectorCredentialPairStatus"]:
        return [
            ConnectorCredentialPairStatus.ACTIVE,
            ConnectorCredentialPairStatus.SCHEDULED,
            ConnectorCredentialPairStatus.INITIAL_INDEXING,
        ]

    @classmethod
    def indexable_statuses(self) -> list["ConnectorCredentialPairStatus"]:
        return self.active_statuses() + [
            ConnectorCredentialPairStatus.PAUSED,
        ]

    def is_active(self) -> bool:
        return self in self.active_statuses()


class ConnectorManageRole(str, PyEnum):
    """A group's role on a cc-pair it manages. Editors change and delete the
    configuration; Operators schedule and monitor indexing."""

    EDITOR = "editor"
    OPERATOR = "operator"


class AccessType(str, PyEnum):
    PUBLIC = "public"
    PRIVATE = "private"
    SYNC = "sync"
    SYNC_RESTRICTED = "sync_restricted"
    # Only the credential owner reads the documents; takes no groups. Distinct
    # from PRIVATE with no groups.
    PERSONAL = "personal"

    def is_perm_synced(self) -> bool:
        return self in (AccessType.SYNC, AccessType.SYNC_RESTRICTED)

    @classmethod
    def perm_synced_types(cls) -> list["AccessType"]:
        return [cls.SYNC, cls.SYNC_RESTRICTED]

    @classmethod
    def data_access_types(cls) -> list["AccessType"]:
        """Types whose data-access groups decide who may read the documents."""
        return [cls.PRIVATE, cls.SYNC_RESTRICTED]


class PairingMode(str, PyEnum):
    """How many cc-pairs a connector has (personal index)."""

    # One pair per connector. Every connector before the personal index.
    SINGLE = "SINGLE"
    # A template: one user pair for each connected user.
    PER_USER = "PER_USER"


class CCPairRole(str, PyEnum):
    """What a cc-pair is to its connector (personal index)."""

    # Every pair before the personal index.
    STANDARD = "STANDARD"
    # The pair of one connected user on a template.
    USER = "USER"
    # The pair of a template that holds the admin credential. It grants no one.
    CONTENT = "CONTENT"


class EmbeddingPrecision(str, PyEnum):
    """Unused. Kept only because old Alembic migrations import it."""

    BFLOAT16 = "bfloat16"
    FLOAT = "float"


class VectorQuantization(str, PyEnum):
    """Scalar quantization of the stored vectors in the OpenSearch index.

    Fewer bits per dimension use less memory but lower recall. It is part of
    the index mapping, so a change needs a reindex into a new index.
    """

    NONE = "none"
    SCALAR_7_BIT = "scalar_7_bit"
    # 32x less vector memory. Needs OpenSearch 3.6 or later.
    SCALAR_1_BIT = "scalar_1_bit"


class UserFileStatus(str, PyEnum):
    PROCESSING = "PROCESSING"
    INDEXING = "INDEXING"
    COMPLETED = "COMPLETED"
    SKIPPED = "SKIPPED"
    FAILED = "FAILED"
    CANCELED = "CANCELED"
    DELETING = "DELETING"


class ChatArtifactIndexStatus(str, PyEnum):
    """Where a published file's newest version stands in the search index.
    INDEXED means its document holds that version. REMOVED means its chat is
    deleted and it has no document; nothing indexes it again."""

    PENDING = "PENDING"
    INDEXED = "INDEXED"
    FAILED = "FAILED"
    REMOVED = "REMOVED"


class HostedPageRole(str, PyEnum):
    """What a user may do with a hosted page, lowest first. A share holds
    VIEWER, COMMENTER or EDITOR, and the page's owner is OWNER. The
    comparisons follow this order, so `max` gives the highest role."""

    VIEWER = "VIEWER"
    COMMENTER = "COMMENTER"
    EDITOR = "EDITOR"
    OWNER = "OWNER"

    @property
    def rank(self) -> int:
        return list(HostedPageRole).index(self)

    def __lt__(self, other: str) -> bool:
        return self.rank < HostedPageRole(other).rank

    def __le__(self, other: str) -> bool:
        return self.rank <= HostedPageRole(other).rank

    def __gt__(self, other: str) -> bool:
        return self.rank > HostedPageRole(other).rank

    def __ge__(self, other: str) -> bool:
        return self.rank >= HostedPageRole(other).rank


HostedPageShareRole = Literal[
    HostedPageRole.VIEWER, HostedPageRole.COMMENTER, HostedPageRole.EDITOR
]


class ThemePreference(str, PyEnum):
    LIGHT = "light"
    DARK = "dark"
    SYSTEM = "system"


class InterfaceFont(str, PyEnum):
    """Font for interface text. Values match web/src/lib/appearance/preferences.ts."""

    DEFAULT = "default"
    SYSTEM = "system"
    OPENDYSLEXIC = "opendyslexic"
    ATKINSON = "atkinson"


class ResponseFont(str, PyEnum):
    """Font for chat response text."""

    MATCH = "match"
    DEFAULT = "default"
    SERIF = "serif"


class MotionPreference(str, PyEnum):
    """Follow the OS reduced-motion setting, or always reduce motion. Values
    match web/src/lib/appearance/preferences.ts."""

    SYSTEM = "system"
    REDUCED = "reduced"


class PopupDismissal(str, PyEnum):
    """Whether toasts close by themselves or stay until the user closes them."""

    AUTO_DISMISS = "auto_dismiss"
    STAY_ON_SCREEN = "stay_on_screen"


class SupportedLanguage(str, PyEnum):
    EN = "en"
    ES = "es"
    PT = "pt"
    FR = "fr"
    DE = "de"
    JA = "ja"
    ZH = "zh"
    KO = "ko"
    AR = "ar"


# Prompts name the language in English so the model gets a word, not a code.
SUPPORTED_LANGUAGE_ENGLISH_NAMES: dict[SupportedLanguage, str] = {
    SupportedLanguage.EN: "English",
    SupportedLanguage.ES: "Spanish",
    SupportedLanguage.PT: "Portuguese",
    SupportedLanguage.FR: "French",
    SupportedLanguage.DE: "German",
    SupportedLanguage.JA: "Japanese",
    SupportedLanguage.ZH: "Simplified Chinese",
    SupportedLanguage.KO: "Korean",
    SupportedLanguage.AR: "Arabic",
}


class DefaultAppMode(str, PyEnum):
    AUTO = "AUTO"
    CHAT = "CHAT"
    SEARCH = "SEARCH"


class DefaultBrowser(str, PyEnum):
    SANDBOX = "SANDBOX"
    CHROME = "CHROME"


class SwitchoverType(str, PyEnum):
    REINDEX = "reindex"
    ACTIVE_ONLY = "active_only"
    INSTANT = "instant"


class BuildSessionStatus(str, PyEnum):
    """Lifecycle of a build session.

    INITIALIZING: reserved identity committed; workspace/OpenCode setup is
                  still reconciling (or was interrupted and is repairable).
    ACTIVE:       workspace, config, and OpenCode session are usable.
    IDLE:         sandbox slept; workspace must be restored before use.
    FAILED:       initialization failed after the sandbox came up; the
                  session identity is retained and repaired on retry.
    """

    INITIALIZING = "initializing"
    ACTIVE = "active"
    IDLE = "idle"
    FAILED = "failed"


class SessionOrigin(str, PyEnum):
    """How a BuildSession was created.

    INTERACTIVE: session started by a user in the Craft UI.
    SCHEDULED:   session started by the scheduled-tasks executor. Sessions
                 with this origin are excluded from the Craft sidebar list.
    SLACK:       session started by a Slack thread mention. Surfaces in
                 Slack (and a future admin list), not the user sidebar.
                 Excluded from the Craft sidebar list.
    """

    INTERACTIVE = "INTERACTIVE"
    SCHEDULED = "SCHEDULED"
    SLACK = "SLACK"


class SharingScope(str, PyEnum):
    PRIVATE = "private"
    PUBLIC_ORG = "public_org"


class ApprovalDecision(str, PyEnum):
    """Terminal decision on a gated action; `decision IS NULL` means pending."""

    APPROVED = "APPROVED"
    REJECTED = "REJECTED"
    EXPIRED = "EXPIRED"


class ApprovalDecidedVia(str, PyEnum):
    # NULL on legacy rows and proxy-written EXPIRED claims.
    USER = "USER"
    PRE_APPROVAL = "PRE_APPROVAL"
    SESSION_GRANT = "SESSION_GRANT"
    # The action policy blocked the action when the user approved it.
    POLICY = "POLICY"
    # Approved for the rest of one chat VM command (`action_approval` only).
    COMMAND_GRANT = "COMMAND_GRANT"
    # The Auto Approve Model found the call of an Auto action safe.
    AUTO_MODEL = "AUTO_MODEL"


class QuestionOutcome(str, PyEnum):
    """How a question that the agent asked the user ended; `outcome IS NULL`
    means it waits."""

    ANSWERED = "ANSWERED"
    CANCELLED = "CANCELLED"
    # The user declined an MCP server's form on its card.
    DECLINED = "DECLINED"


class QuestionAnsweredVia(str, PyEnum):
    CARD = "CARD"
    MESSAGE = "MESSAGE"


class ScheduledTaskStatus(str, PyEnum):
    ACTIVE = "ACTIVE"
    PAUSED = "PAUSED"
    # The rule has no more fires (COUNT or UNTIL). The task keeps its runs.
    COMPLETED = "COMPLETED"


class ScheduledTaskRunStatus(str, PyEnum):
    QUEUED = "QUEUED"
    RUNNING = "RUNNING"
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"
    SKIPPED = "SKIPPED"
    AWAITING_APPROVAL = "AWAITING_APPROVAL"
    CANCELLED = "CANCELLED"

    def is_terminal(self) -> bool:
        """Terminal statuses produce no further state transitions."""
        return self in (
            ScheduledTaskRunStatus.SUCCEEDED,
            ScheduledTaskRunStatus.FAILED,
            ScheduledTaskRunStatus.SKIPPED,
            ScheduledTaskRunStatus.CANCELLED,
        )

    def has_results(self) -> bool:
        """The owner has something new to open in the run's chat."""
        return self.is_terminal() or self is ScheduledTaskRunStatus.AWAITING_APPROVAL


class ScheduledTaskTriggerSource(str, PyEnum):
    SCHEDULED = "SCHEDULED"
    MANUAL_RUN_NOW = "MANUAL_RUN_NOW"


class ScheduledTaskErrorClass(str, PyEnum):
    """Closed set of values for ``ScheduledTaskRun.error_class``.

    Every code path that writes ``error_class`` must use a member of
    this enum — the column is intentionally a closed set so dashboards
    and triage queries can pivot on a known vocabulary. For unexpected
    runtime failures of the chat turn, use ``AGENT_EXCEPTION`` and put
    the message in ``error_detail``. Older rows can hold Craft-era values.
    """

    # Dropped runs: no worker ran the run. They do not notify and do not
    # count toward the pause, because the task did not fail.
    # No worker took the run from the queue within the queue residency.
    NO_WORKER = "no_worker"
    # A worker took the run, but the run made no chat response in time.
    WORKER_STOPPED = "worker_stopped"
    # Older rows only: the earlier name of both dropped classes.
    STUCK = "stuck"
    TIMEOUT = "timeout"
    AGENT_EXCEPTION = "agent_exception"
    SUPERSEDED_BY_NEXT_FIRE = "superseded_by_next_fire"
    APPROVAL_TIMEOUT = "approval_timeout"
    # Older rows only: a run waited 7 days for an integration.
    INTEGRATION_WAIT_TIMEOUT = "integration_wait_timeout"
    # The run stopped on a connect card; an answer resumes it.
    NEEDS_INTEGRATION = "needs_integration"
    # The owner hard-deleted the run's chat; the run keeps no chat id.
    CHAT_DELETED = "chat_deleted"
    # The owner is inactive or lost chat access; the task is paused.
    OWNER_CANNOT_CHAT = "owner_cannot_chat"
    RATE_LIMITED = "rate_limited"
    # The model provider failed with a passing error (a rate limit or an
    # outage) after the retries of the LLM layer.
    PROVIDER_UNAVAILABLE = "provider_unavailable"
    USER_CANCELLED = "user_cancelled"
    # A SUCCEEDED run whose agent used all its steps before it finished.
    STEP_LIMIT = "step_limit"
    # The response of a run with a page ended, and the run had not published
    # a version of that page.
    PAGE_NOT_UPDATED = "page_not_updated"
    # The task's page is gone. The run did not start, and an active task is
    # paused.
    PAGE_GONE = "page_gone"


class ScheduledTaskSkipReason(str, PyEnum):
    """Well-known values for ``ScheduledTaskRun.skip_reason``."""

    PRIOR_IN_FLIGHT = "prior_in_flight"
    # Hosted pages are off, so a task that names a page starts no run.
    HOSTED_PAGES_OFF = "hosted_pages_off"
    # Older rows only: a fire skipped while a run waited for an integration.
    NEEDS_SIGN_IN = "needs_sign_in"


class SandboxStatus(str, PyEnum):
    PROVISIONING = "provisioning"
    RUNNING = "running"
    SLEEPING = "sleeping"  # Pod terminated, snapshots saved to FileStore
    TERMINATED = "terminated"
    FAILED = "failed"

    def is_active(self) -> bool:
        """Check if sandbox is in an active state (running)."""
        return self == SandboxStatus.RUNNING

    def is_terminal(self) -> bool:
        """Check if sandbox is in a terminal state."""
        return self in (SandboxStatus.TERMINATED, SandboxStatus.FAILED)


class ActionPolicy(str, PyEnum):
    """What the egress layer does with an outbound request once it has been
    matched to an action of a connected integration."""

    ALWAYS = "ALWAYS"  # auto-approve: the call proceeds without prompting
    ASK = "ASK"  # require approval: the user accepts or denies in-session
    DENY = "DENY"  # block the call outright


# Strictness ordering: higher = stricter. When one request matches several
# actions, the strictest policy governs (sort/`max` with this key); readers
# of a persisted `actions` list rely on `actions[0]` being the strictest.
POLICY_SEVERITY: dict[ActionPolicy, int] = {
    ActionPolicy.ALWAYS: 0,
    ActionPolicy.ASK: 1,
    ActionPolicy.DENY: 2,
}


class PatType(str, PyEnum):
    USER = "USER"


class ArtifactType(str, PyEnum):
    WEB_APP = "web_app"
    PPTX = "pptx"
    DOCX = "docx"
    IMAGE = "image"
    MARKDOWN = "markdown"
    EXCEL = "excel"
    PDF = "pdf"
    CSV = "csv"
    CODE = "code"
    DIRECTORY = "directory"
    AUDIO = "audio"
    VIDEO = "video"
    ARCHIVE = "archive"
    FILE = "file"


class ReceiptStatus(str, PyEnum):
    """Lifecycle of an external-action receipt. The full contract lives on
    ActionReceipt."""

    PENDING = "pending"
    CONFIRMED = "confirmed"
    FAILED = "failed"
    UNKNOWN = "unknown"


class HierarchyNodeType(str, PyEnum):
    """Types of hierarchy nodes across different sources"""

    FOLDER = "folder"

    SOURCE = "source"  # Root node for a source (e.g., "Google Drive")

    # Placeholder created when a child is indexed before its parent exists in the DB.
    # Promoted to the real type when the parent page is later processed.
    STUB = "stub"

    SHARED_DRIVE = "shared_drive"
    MY_DRIVE = "my_drive"

    SPACE = "space"
    PAGE = "page"  # Confluence pages can be both hierarchy nodes AND documents

    PROJECT = "project"

    DATABASE = "database"
    WORKSPACE = "workspace"

    SITE = "site"
    DRIVE = "drive"  # Document library within a site

    CHANNEL = "channel"

    MAILBOX = "mailbox"


class LLMModelFlowType(str, PyEnum):
    """A capability of a model. Which model does a job is a ModelRole."""

    CHAT = "chat"
    VISION = "vision"
    REASONING = "reasoning"
    DECISION = "decision"
    IMAGE_GENERATION = "image_generation"
    STT = "stt"
    TTS = "tts"


class LLMProviderPurpose(str, PyEnum):
    """The one section of AI Providers an llm_provider row serves. A chat row
    holds chat, vision, reasoning and image models; a decision row only
    decision models; a voice row only STT and TTS models. Two sections of one
    vendor are two rows, each with its own key, name and access."""

    CHAT = "chat"
    DECISION = "decision"
    VOICE = "voice"


class ModelRole(str, PyEnum):
    """A job the deployment gives one model, e.g. answering chats. The model's
    capabilities (its LLMModelFlowType rows) must service the role; see
    ROLE_REQUIREMENTS in onyx/db/llm.py."""

    CHAT = "chat"
    IMAGE_PROCESSING = "image_processing"
    CHAT_NAMING = "chat_naming"
    SEARCH_SELECTION = "search_selection"
    AUTO_APPROVAL = "auto_approval"
    IMAGE_GENERATION = "image_generation"
    STT = "stt"
    TTS = "tts"
    MEMORY_DREAMING = "memory_dreaming"


class HookPoint(str, PyEnum):
    DOCUMENT_INGESTION = "document_ingestion"
    DOCUMENT_PUSH = "document_push"
    QUERY_PROCESSING = "query_processing"


class HookFailStrategy(str, PyEnum):
    HARD = "hard"  # exception propagates, pipeline aborts
    SOFT = "soft"  # log error, return original input, pipeline continues


# Old values read as their new member. Remove "manage:skills" in the release after
# the one that renamed it.
LEGACY_PERMISSION_ALIASES: dict[str, str] = {"manage:skills": "manage:plugins"}


class Permission(str, PyEnum):
    """
    Permission tokens for group-based authorization and PAT scoping.
    full_admin_panel_access is an override — if present, any permission
    check passes.

    The read:*/write:* "API-surface scopes" are coarser than the capability
    tokens: they name request surfaces (search, chat, admin-read) rather than
    admin capabilities. They are implied by basic / admin (so they're never
    granted directly to a group) and exist primarily to scope Personal Access
    Tokens.
    """

    BASIC_ACCESS = "basic"

    # Read tokens — implied only, never granted directly
    READ_CONNECTORS = "read:connectors"
    READ_DOCUMENT_SETS = "read:document_sets"
    READ_AGENTS = "read:agents"
    READ_USERS = "read:users"
    READ_USER_GROUPS = "read:user_groups"

    READ_SEARCH = "read:search"
    READ_CHAT = "read:chat"
    WRITE_CHAT = "write:chat"
    READ_ADMIN = "read:admin"
    GENERATE_IMAGE = "generate:image"
    USE_LLM_GATEWAY = "use:llm_gateway"

    ADD_AGENTS = "add:agents"
    MANAGE_AGENTS = "manage:agents"
    MANAGE_DOCUMENT_SETS = "manage:document_sets"
    MANAGE_CONNECTORS = "manage:connectors"
    MANAGE_LLMS = "manage:llms"

    READ_AGENT_ANALYTICS = "read:agent_analytics"
    MANAGE_ACTIONS = "manage:actions"
    CREATE_INTEGRATIONS = "create:integrations"
    MANAGE_PLUGINS = "manage:plugins"
    CREATE_PLUGINS = "create:plugins"
    READ_QUERY_HISTORY = "read:query_history"
    MANAGE_USER_GROUPS = "manage:user_groups"
    CREATE_USER_API_KEYS = "create:user_api_keys"
    MANAGE_SERVICE_ACCOUNT_API_KEYS = "manage:service_account_api_keys"
    MANAGE_BOTS = "manage:bots"
    # Download any chat's files by chat session ID and file ID, for agents
    # behind MCP servers. Checked as an explicit grant: admin rights do not
    # include it.
    READ_MCP_CHAT_FILES = "read:mcp_chat_files"

    # Role scopes — a bundle token implying the surfaces a given machine
    # identity may use. PAT-only; never granted to a group/user.
    CRAFT_SANDBOX = "craft_sandbox"

    FULL_ADMIN_PANEL_ACCESS = "admin"

    # Permissions that are implied by other grants and must never be stored
    # directly in the permission_grant table.
    IMPLIED: ClassVar[frozenset[Permission]]

    @classmethod
    def _missing_(cls, value: object) -> Permission | None:
        if isinstance(value, str) and value in LEGACY_PERMISSION_ALIASES:
            return cls(LEGACY_PERMISSION_ALIASES[value])
        return None


Permission.IMPLIED = frozenset(
    {
        Permission.READ_CONNECTORS,
        Permission.READ_DOCUMENT_SETS,
        Permission.READ_AGENTS,
        Permission.READ_USERS,
        Permission.READ_USER_GROUPS,
        Permission.READ_SEARCH,
        Permission.READ_CHAT,
        Permission.WRITE_CHAT,
        Permission.READ_ADMIN,
        Permission.GENERATE_IMAGE,
        Permission.USE_LLM_GATEWAY,
    }
)


class PermissionAuthority(PyEnum):
    """The authority a user holds for a permission, returned by has_permission.

    GLOBAL: holds the token outright / admin — unrestricted. SCOPED: group
    manager — only within managed groups. NONE: not authorized. A scoped grant
    is group-qualified, so it can't be a flat bool; callers act on the kind.
    """

    GLOBAL = "global"
    SCOPED = "scoped"
    NONE = "none"


class PersonaSharePermission(str, PyEnum):
    """Level granted by a persona share row (user or group), or to the whole
    org via `Persona.public_permission`."""

    EDITOR = "EDITOR"
    VIEWER = "VIEWER"


class SkillSharePermission(str, PyEnum):
    """Level granted by a plugin share row (user or group)."""

    EDITOR = "EDITOR"
    VIEWER = "VIEWER"


class SkillAccessLevel(str, PyEnum):
    """Computed access the requesting user holds on a skill."""

    OWNER = "OWNER"
    EDITOR = "EDITOR"
    VIEWER = "VIEWER"


class PersonaAccessLevel(str, PyEnum):
    """Computed access the requesting user holds on a persona.

    OWNER outranks share rows; admins are reported as EDITOR unless owner."""

    OWNER = "OWNER"
    EDITOR = "EDITOR"
    VIEWER = "VIEWER"


class PersonaSharingStatus(str, PyEnum):
    """Derived share state computed from a persona's columns by the sharing
    helpers (no DB column of its own): group-owned or row-shared counts as
    SHARED even with an empty share list; PUBLIC wins over both."""

    PRIVATE = "PRIVATE"
    SHARED = "SHARED"
    PUBLIC = "PUBLIC"


class SignInMethodKind(str, PyEnum):
    """A way that a user signed in. A user holds a password or a link to an
    SSO provider, so an admin can take one away. An emailed link and a JWT
    are open to every allowed user while the workspace setting is on, so
    their rows only show that the user came in that way."""

    PASSWORD = "PASSWORD"
    SSO = "SSO"
    EMAIL_LINK = "EMAIL_LINK"
    JWT = "JWT"

    def is_held_by_the_user(self) -> bool:
        return self in (SignInMethodKind.PASSWORD, SignInMethodKind.SSO)


class SSOProviderType(str, PyEnum):
    # name == value: Enum(native_enum=False) columns persist the member name,
    # so the two must match to round-trip (repo-wide convention).
    GOOGLE_OAUTH = "GOOGLE_OAUTH"
    OIDC = "OIDC"
    SAML = "SAML"


class SystemUsageAttribution(str, PyEnum):
    ATTRIBUTED = "ATTRIBUTED"
    UNATTRIBUTED = "UNATTRIBUTED"


class UsageActorKind(str, PyEnum):
    USER = "USER"
    SYSTEM = "SYSTEM"


class IncognitoRecordMode(str, PyEnum):
    """What a workspace retains from an incognito chat.

    Both modes keep the chat out of the owner's own history and refuse memory
    writes. The mode governs what else the workspace may record. Every mode
    meters usage, since token rate limits read those rows and incognito must
    never become a quota-evasion route. Feature-off is deliberately not a
    member: disabling incognito is an admin setting, never a mode pinned on a
    session.

    Values differ from member names here, so the column storing this passes
    ``values_callable`` to persist the value rather than the default name.
    """

    # Content persists as an ordinary chat, hidden only from the owner's own
    # surfaces (history, search, project lists).
    FULL_HISTORY = "full_history"
    USAGE_ONLY = "usage_only"

    @classmethod
    def from_context_value(cls, value: str | None) -> "IncognitoRecordMode | None":
        """None outside incognito. Unknown values fail closed to USAGE_ONLY."""
        if value is None:
            return None
        try:
            return cls(value)
        except ValueError:
            return cls.USAGE_ONLY

    @property
    def persists_content(self) -> bool:
        """Whether conversation content may be written to chat_message rows.

        Content-free modes still write the rows, with empty text and real
        token counts. False means content is never written, not
        written-and-hidden: deletion is not atomic across WAL, replicas,
        and backups.
        """
        return self is IncognitoRecordMode.FULL_HISTORY

    @property
    def emits_external_traces(self) -> bool:
        """Whether spans may reach external trace processors.

        Redacting a payload still sends a request to a destination the trust
        boundary denies, so suppression is total rather than scrubbed. Internal
        spans always run: the usage ledger is a tracing processor consuming
        them, so metering needs no egress.
        """
        return self is IncognitoRecordMode.FULL_HISTORY

    @property
    def fires_hooks(self) -> bool:
        """Whether the query-processing hook may run.

        The hook ships the raw query and the user's email to a customer-
        configured endpoint before persistence, which the trust boundary denies
        for anything but a fully-recorded chat.
        """
        return self is IncognitoRecordMode.FULL_HISTORY


def record_mode_persists_content(mode: IncognitoRecordMode | None) -> bool:
    """None is an ordinary chat, which always persists content."""
    return mode is None or mode.persists_content


class CapabilityCheckTrigger(str, PyEnum):
    """What initiated a capability-check run."""

    MANUAL = "manual"
    CREDENTIAL_CREATED = "credential_created"
    CC_PAIR_VALIDATION = "cc_pair_validation"
    INDEXING_ATTEMPT = "indexing_attempt"
    PERM_SYNC_ATTEMPT = "perm_sync_attempt"
    CONNECTOR_CONFIG_UPDATE = "connector_config_update"
    SCHEDULED = "scheduled"


class CapabilityCheckRunStatus(str, PyEnum):
    """How one run in a pair's check history ended. FAILED means a required,
    applicable check failed; other failures leave the run PASSED."""

    RUNNING = "running"
    PASSED = "passed"
    FAILED = "failed"
    FAILED_TO_RUN = "failed_to_run"


class CapabilityReportRunStatus(str, PyEnum):
    """Lifecycle of one persisted capability-report row.

    Kept separate from the report payload so the last COMPLETED report stays
    readable while a re-run is RUNNING.
    """

    RUNNING = "running"
    COMPLETED = "completed"
    FAILED_TO_RUN = "failed_to_run"


class MarketplaceKind(str, PyEnum):
    """Where a plugin comes from. A marketplace grants no access."""

    USER_UPLOADS = "user_uploads"
    ORGANIZATION_LIBRARY = "organization_library"
    GITHUB = "github"
    # The marketplace of the built-ins. It is code and has no row
    # (`onyx.skills.built_in.ONYX_MARKETPLACE_ID`).
    ONYX = "onyx"


class PluginPublishingPolicy(str, PyEnum):
    """The admin Publishing setting. It governs owners and editors; an
    organization-wide plugin manager always publishes at once."""

    OPEN = "OPEN"
    REQUIRES_REVIEW = "REQUIRES_REVIEW"
    OFF = "OFF"


class PluginHooksPolicy(str, PyEnum):
    """The admin Plugin hooks setting: which plugins' hooks run. Like Claude
    Code's ``allowManagedHooksOnly`` and ``disableAllHooks``."""

    ALL = "ALL"
    # Only published plugins that are Required or Installed by default.
    ORG_INSTALLED = "ORG_INSTALLED"
    OFF = "OFF"


class PluginReviewStatus(str, PyEnum):
    """The state of one request to publish a plugin version. A newer request
    or a publish without review supersedes a pending one. PUBLISHED records
    a publish without review: it is the version's newest decision, but it is
    not a request, so the activity does not list it."""

    PENDING = "PENDING"
    APPROVED = "APPROVED"
    DENIED = "DENIED"
    SUPERSEDED = "SUPERSEDED"
    PUBLISHED = "PUBLISHED"


class PluginInstallationPolicy(str, PyEnum):
    """Install setting of a plugin, a group override or a marketplace default.
    A marketplace default cannot be REQUIRED."""

    REQUIRED = "REQUIRED"
    DEFAULT = "DEFAULT"
    AVAILABLE = "AVAILABLE"
    NOT_AVAILABLE = "NOT_AVAILABLE"


class IntegrationKind(str, PyEnum):
    MCP = "mcp"
    API = "api"


class ApiAppType(str, PyEnum):
    REST = "rest"
    GRAPHQL = "graphql"


class IntegrationAuthMode(str, PyEnum):
    NONE = "none"
    SHARED = "shared"
    INDIVIDUAL = "individual"


class IntegrationAuthMethod(str, PyEnum):
    OAUTH2 = "oauth2"
    API_KEY = "api_key"
    ONYX_LOGIN = "onyx_login"
    MANAGED = "managed"
    CLIENT_CREDENTIALS = "client_credentials"


class IntegrationActionSource(str, PyEnum):
    """Where an integration_action row comes from. A sync from that source
    rewrites it."""

    MCP = "mcp"
    # An operation of an OpenAPI spec.
    OPENAPI = "openapi"
    GRAPHQL = "graphql"
    EXTERNAL_APP = "external_app"


class IntegrationOAuthProviderMode(str, PyEnum):
    MANUAL = "manual"
    DISCOVERY = "discovery"
    # Onyx's own client of a catalog entry, which an admin picked. The
    # deployment gives its ID and secret at each use; the servers publish the
    # endpoints, as with discovery.
    ONYX = "onyx"

    @property
    def discovers(self) -> bool:
        """The MCP servers publish the OAuth endpoints and scopes."""
        return self in (
            IntegrationOAuthProviderMode.DISCOVERY,
            IntegrationOAuthProviderMode.ONYX,
        )


class OAuthTokenEndpointAuthMethod(str, PyEnum):
    """How a confidential client authenticates at the token endpoint
    (RFC 6749 2.3.1)."""

    CLIENT_SECRET_BASIC = "client_secret_basic"
    CLIENT_SECRET_POST = "client_secret_post"


class IntegrationConnectionStatus(str, PyEnum):
    CONNECTED = "connected"
    NEEDS_RECONNECT = "needs_reconnect"


class IntegrationLegacyFormat(str, PyEnum):
    """The old secret format that the integration tables migration copied
    as it was (``legacy_format``)."""

    MCP_CONFIG = "mcp_config"
    # The field values of a URL-pattern app that a migration made a REST app.
    EXTERNAL_APP_ORG = "external_app_org"
    EXTERNAL_APP_USER = "external_app_user"
    OAUTH_USER_TOKEN = "oauth_user_token"
    TOOL_HEADERS = "tool_headers"


class IntegrationActionPolicyValue(str, PyEnum):
    ALLOW = "allow"
    ASK = "ask"
    BLOCKED = "blocked"


class LinkValue(str, PyEnum):
    """The setting of one action on an agent or a task link."""

    INHERIT = "inherit"
    ALLOW = "allow"
    ASK = "ask"
    BLOCKED = "blocked"


class ConnectorEventType(str, PyEnum):
    """What an inbound connector event says happened to one document."""

    UPSERT = "upsert"
    DELETE = "delete"


class ConnectorEventStatus(str, PyEnum):
    """Lifecycle of one row in `connector_event_inbox`.

    IN_PROGRESS means an index attempt has claimed the row. The next run of the
    same pair settles it against that attempt's outcome.
    """

    PENDING = "pending"
    IN_PROGRESS = "in_progress"
    COMPLETED = "completed"
    FAILED = "failed"


class UsageType(str, PyEnum):
    """What a tenant usage limit counts."""

    LLM_COST = "llm_cost_cents"
    CHUNKS_INDEXED = "chunks_indexed"
    API_CALLS = "api_calls"
    NON_STREAMING_API_CALLS = "non_streaming_api_calls"
    IMAGE_GENERATIONS = "image_generations"
    SANDBOX_SECONDS = "sandbox_seconds"
    MESSAGES = "messages"
    DEEP_RESEARCH_RUNS = "deep_research_runs"
    CONNECTORS = "connectors"
    STORAGE_BYTES = "storage_bytes"
    MCP_SERVERS = "mcp_servers"
    # Custom APIs: OpenAPI (and REST without a spec) and GraphQL integrations.
    CUSTOM_APIS = "custom_apis"
    # People in the tenant: its users and its pending invites.
    USERS = "users"


class WindowAnchor(str, PyEnum):
    """What a limit's periods follow."""

    CALENDAR = "calendar"
    # Periods start at the tenant's trial start. With a 7-day length: days 1-7,
    # then days 8-14, and so on. With no length: one period for the whole trial.
    TENANT_START = "tenant_start"
