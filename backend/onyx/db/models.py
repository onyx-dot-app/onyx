import datetime
import json
from typing import Annotated, Any, Literal, NotRequired, get_args
from uuid import UUID, uuid4

from fastapi_users_db_sqlalchemy import (
    SQLAlchemyBaseOAuthAccountTableUUID,
    SQLAlchemyBaseUserTableUUID,
)
from fastapi_users_db_sqlalchemy.access_token import SQLAlchemyBaseAccessTokenTableUUID
from fastapi_users_db_sqlalchemy.generics import TIMESTAMPAware
from pydantic import BaseModel, BeforeValidator, Field, JsonValue, ValidationError
from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Enum,
    Float,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    Numeric,
    PrimaryKeyConstraint,
    Sequence,
    String,
    Text,
    UniqueConstraint,
    and_,
    case,
    desc,
    event,
    exists,
    func,
    inspect,
    literal,
    select,
    text,
    true,
    type_coerce,
    update,
)
from sqlalchemy.dialects import postgresql
from sqlalchemy.dialects.postgresql import JSONB as PGJSONB
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.dialects.postgresql import aggregate_order_by
from sqlalchemy.engine import Connection
from sqlalchemy.engine.interfaces import Dialect
from sqlalchemy.ext.hybrid import hybrid_property
from sqlalchemy.orm import (
    DeclarativeBase,
    Mapped,
    Mapper,
    column_property,
    declared_attr,
    mapped_column,
    relationship,
    validates,
)
from sqlalchemy.sql.elements import ColumnElement
from sqlalchemy.types import LargeBinary, TypeDecorator
from typing_extensions import TypedDict  # noreorder

from onyx.agents.models import (
    ExecutionStatus,
    InputSource,
    MessageDelivery,
    RunFailure,
    RunStatus,
)
from onyx.auth.constants import OAUTH_PROVIDER_MAX_HOST_LENGTH
from onyx.chat.mention_models import (
    Mention,
    PickedSkillMessage,
    PromptMention,
    RecordedMention,
)
from onyx.chat.research_models import ResearchAgentCallResult, ResearchConfiguration
from onyx.configs.constants import (
    ANONYMOUS_USER_UUID,
    DEFAULT_BOOST,
    DocumentSource,
    FederatedConnectorSource,
    FileOrigin,
    MessageType,
    MilestoneRecordType,
    NotificationType,
    SearchFeedbackType,
    TokenRateLimitAction,
    TokenRateLimitPeriod,
    TokenRateLimitScope,
)
from onyx.connectors.models import InputType
from onyx.context.search.models import SearchDocsResponse
from onyx.db.backfill_models import PendingBackfill
from onyx.db.enums import (
    AccessType,
    AccountType,
    ApiAppType,
    ApprovalDecidedVia,
    ApprovalDecision,
    ArtifactType,
    BuildSessionStatus,
    CapabilityCheckRunStatus,
    CapabilityCheckTrigger,
    CapabilityReportRunStatus,
    CCPairRole,
    ChatArtifactIndexStatus,
    ChatSessionSharedStatus,
    ConnectorCredentialPairStatus,
    ConnectorEventStatus,
    ConnectorEventType,
    ConnectorManageRole,
    DefaultAppMode,
    DefaultBrowser,
    GrantSource,
    HierarchyNodeType,
    HookFailStrategy,
    HookPoint,
    HostedPageRole,
    IncognitoRecordMode,
    IndexAttemptErrorResolvedReason,
    IndexingMode,
    IndexingStatus,
    IndexModelStatus,
    IndexReclaimStatus,
    IntegrationActionPolicyValue,
    IntegrationActionSource,
    IntegrationAuthMethod,
    IntegrationAuthMode,
    IntegrationConnectionStatus,
    IntegrationKind,
    IntegrationOAuthProviderMode,
    InterfaceFont,
    LinkValue,
    LLMModelFlowType,
    LLMProviderPurpose,
    MarketplaceKind,
    MCPAuthenticationPerformer,
    MCPAuthenticationType,
    MCPOAuthProviderMode,
    MCPServerStatus,
    MCPTransport,
    ModelRole,
    MotionPreference,
    NotificationSeverity,
    OAuthTokenEndpointAuthMethod,
    PairingMode,
    PatType,
    Permission,
    PermissionSyncStatus,
    PersonaSharePermission,
    PluginInstallationPolicy,
    PluginReviewStatus,
    PopupDismissal,
    PortAttemptStatus,
    ProcessingMode,
    QuestionAnsweredVia,
    QuestionOutcome,
    ReceiptStatus,
    ResponseFont,
    SandboxStatus,
    ScheduledTaskRunStatus,
    ScheduledTaskStatus,
    ScheduledTaskTriggerSource,
    SessionOrigin,
    SharingScope,
    SignInMethodKind,
    SkillSharePermission,
    SSOProviderType,
    SwitchoverType,
    SyncAttemptErrorResolvedReason,
    SyncEntityKind,
    SyncStatus,
    SyncType,
    SystemUsageAttribution,
    TaskStatus,
    ThemePreference,
    UsageActorKind,
    UsageType,
    UserFileStatus,
    VectorQuantization,
    WindowAnchor,
)
from onyx.db.index_attempt_metrics_models import IndexAttemptStage
from onyx.db.pydantic_type import PydanticListType, PydanticType
from onyx.file_store.models import FileDescriptor
from onyx.kg.models import KGEntityTypeAttributes, KGStage
from onyx.llm.models import (
    AssistantMessage,
    ReasoningEffort,
    ToolResultMessage,
    UserChatDefaults,
)
from onyx.llm.override_models import LLMOverride, PromptOverride
from onyx.natural_language_processing.vertex_auth import VertexEmbeddingConfigDict
from onyx.server.security.models import IncognitoAvailability, SSRFProtectionLevel
from onyx.skills.models import SkillOmission
from onyx.tools.models import (
    CustomToolCallSummary,
    FileReadResult,
    LegacyMemoryResult,
    LlmPythonExecutionResult,
    MemoryResult,
    ToolExecutionError,
    ToolOptions,
)
from onyx.tools.tool_implementations.code_mode.models import CodeModeExecutionResult
from onyx.tools.tool_implementations.images.models import FinalImageGenerationResponse
from onyx.tools.tool_implementations.question.models import QuestionToolDetails
from onyx.tools.tool_implementations.sandbox.models import (
    ApplyPatchResult,
    PublishedFiles,
    SandboxExecResult,
)
from onyx.tools.tool_implementations.subagents.models import (
    AgentWaitDetails,
    ChatConfiguration,
    MentionAnswerDetails,
)
from onyx.tools.tool_implementations.web_search.models import WebContentProviderConfig
from onyx.utils.encryption import decrypt_bytes_to_string, encrypt_string_to_bytes
from onyx.utils.headers import HeaderItemDict
from onyx.utils.logger import setup_logger
from onyx.utils.sensitive import SensitiveValue
from onyx.utils.special_types import JSON_ro
from shared_configs.configs import MULTI_TENANT, POSTGRES_DEFAULT_SCHEMA
from shared_configs.enums import EmbeddingProvider

# TODO: After anonymous user migration has been deployed, make user_id columns NOT NULL
# and update Mapped[User | None] relationships to Mapped[User] where needed.


logger = setup_logger()

PROMPT_LENGTH = 5_000_000


class Base(DeclarativeBase):
    __abstract__ = True


class _EncryptedBase(TypeDecorator):
    """Base for encrypted column types that wrap values in SensitiveValue."""

    impl = LargeBinary
    cache_ok = True
    _is_json: bool = False

    def wrap_raw(self, value: Any) -> SensitiveValue:
        """Encrypt a raw value and wrap it in SensitiveValue.

        Called by the attribute set event so the Python-side type is always
        SensitiveValue, regardless of whether the value was loaded from the DB
        or assigned in application code.
        """
        if self._is_json:
            if not isinstance(value, dict):
                raise TypeError(
                    f"EncryptedJson column expected dict, got {type(value).__name__}"
                )
            raw_str = json.dumps(value)
        else:
            if not isinstance(value, str):
                raise TypeError(
                    f"EncryptedString column expected str, got {type(value).__name__}"
                )
            raw_str = value
        return SensitiveValue(
            encrypted_bytes=encrypt_string_to_bytes(raw_str),
            decrypt_fn=decrypt_bytes_to_string,
            is_json=self._is_json,
        )

    def compare_values(self, x: Any, y: Any) -> bool:
        if x is None or y is None:
            return x == y
        if isinstance(x, SensitiveValue):
            x = x.get_value(apply_mask=False)
        if isinstance(y, SensitiveValue):
            y = y.get_value(apply_mask=False)
        return x == y


class EncryptedString(_EncryptedBase):
    # Must redeclare cache_ok in this child class since we explicitly redeclare _is_json
    cache_ok = True
    _is_json: bool = False

    def process_bind_param(
        self,
        value: str | SensitiveValue[str] | None,
        dialect: Dialect,  # noqa: ARG002
    ) -> bytes | None:
        if value is not None:
            # Handle both raw strings and SensitiveValue wrappers
            if isinstance(value, SensitiveValue):
                # Get raw value for storage
                value = value.get_value(  # ty: ignore[invalid-assignment]
                    apply_mask=False
                )
            return encrypt_string_to_bytes(value)  # ty: ignore[invalid-argument-type]
        return value

    def process_result_value(
        self,
        value: bytes | None,
        dialect: Dialect,  # noqa: ARG002
    ) -> SensitiveValue[str] | None:
        if value is not None:
            return SensitiveValue(
                encrypted_bytes=value,
                decrypt_fn=decrypt_bytes_to_string,
                is_json=False,
            )
        return None


class EncryptedJson(_EncryptedBase):
    cache_ok = True
    _is_json: bool = True

    def process_bind_param(
        self,
        value: dict[str, Any] | SensitiveValue[dict[str, Any]] | None,
        dialect: Dialect,  # noqa: ARG002
    ) -> bytes | None:
        if value is not None:
            if isinstance(value, SensitiveValue):
                value = value.get_value(  # ty: ignore[invalid-assignment]
                    apply_mask=False
                )
            json_str = json.dumps(value)
            return encrypt_string_to_bytes(json_str)
        return value

    def process_result_value(
        self,
        value: bytes | None,
        dialect: Dialect,  # noqa: ARG002
    ) -> SensitiveValue[dict[str, Any]] | None:
        if value is not None:
            return SensitiveValue(
                encrypted_bytes=value,
                decrypt_fn=decrypt_bytes_to_string,
                is_json=True,
            )
        return None


_REGISTERED_ATTRS: set[str] = set()


@event.listens_for(Mapper, "mapper_configured")
def _register_sensitive_value_set_events(
    mapper: Mapper,
    class_: type,
) -> None:
    """Auto-wrap raw values in SensitiveValue when assigned to encrypted columns."""
    for prop in mapper.column_attrs:
        for col in prop.columns:
            if isinstance(col.type, _EncryptedBase):
                col_type = col.type
                attr = getattr(class_, prop.key)  # ods: ignore[getattr]

                # Guard against double-registration (e.g. if mapper is
                # re-configured in test setups)
                attr_key = f"{class_.__qualname__}.{prop.key}"
                if attr_key in _REGISTERED_ATTRS:
                    continue
                _REGISTERED_ATTRS.add(attr_key)

                @event.listens_for(attr, "set", retval=True)
                def _wrap_value(
                    target: Any,  # noqa: ARG001
                    value: Any,
                    oldvalue: Any,  # noqa: ARG001
                    initiator: Any,  # noqa: ARG001
                    _col_type: _EncryptedBase = col_type,
                ) -> Any:
                    if value is not None and not isinstance(value, SensitiveValue):
                        return _col_type.wrap_raw(value)
                    return value


class NullFilteredString(TypeDecorator):
    impl = String
    # This type's behavior is fully deterministic and doesn't depend on any external factors.
    cache_ok = True

    def process_bind_param(
        self,
        value: str | None,
        dialect: Dialect,  # noqa: ARG002
    ) -> str | None:
        if value is not None and "\x00" in value:
            logger.warning("NUL characters found in value: %s", value)
            return value.replace("\x00", "")
        return value

    def process_result_value(
        self,
        value: str | None,
        dialect: Dialect,  # noqa: ARG002
    ) -> str | None:
        return value


# Releases without migration ca7cc9a98a6b write RECLAIMED as this value on every
# database. The migration rewrites it to "RECLAIMED", but those releases can still
# write it beside this version during a rolling deploy, or after a rollback; the
# migration does not run again on the next upgrade.
_SHORT_RECLAIMED_DB_VALUE = "RECLAIMD"


class IndexReclaimStatusType(TypeDecorator):
    """Stores an IndexReclaimStatus by member name, as a non-native Enum does, and
    also reads _SHORT_RECLAIMED_DB_VALUE as RECLAIMED.

    A SQL comparison with RECLAIMED misses rows that hold the short value. Compare
    with the other statuses instead."""

    impl = String
    cache_ok = True

    def process_bind_param(
        self,
        value: IndexReclaimStatus | None,
        dialect: Dialect,  # noqa: ARG002
    ) -> str | None:
        if value is None:
            return None
        return value.name

    def process_result_value(
        self,
        value: str | None,
        dialect: Dialect,  # noqa: ARG002
    ) -> IndexReclaimStatus | None:
        if value is None:
            return None
        if value == _SHORT_RECLAIMED_DB_VALUE:
            return IndexReclaimStatus.RECLAIMED
        return IndexReclaimStatus[value]


"""
Auth/Authz (users, permissions, access) Tables
"""


class User__UserGroup(Base):
    __tablename__ = "user__user_group"

    __table_args__ = (Index("ix_user__user_group_user_id", "user_id"),)

    # Group-manager role binding for this (user, group) edge.
    is_manager: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )

    user_group_id: Mapped[int] = mapped_column(
        ForeignKey("user_group.id"), primary_key=True
    )
    user_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("user.id", ondelete="CASCADE"), primary_key=True, nullable=True
    )


class PermissionGrant(Base):
    __tablename__ = "permission_grant"

    __table_args__ = (
        UniqueConstraint(
            "group_id", "permission", name="uq_permission_grant_group_permission"
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    group_id: Mapped[int] = mapped_column(
        ForeignKey("user_group.id", ondelete="CASCADE"), nullable=False
    )
    permission: Mapped[Permission] = mapped_column(
        Enum(
            Permission,
            native_enum=False,
            values_callable=lambda x: [e.value for e in x],
        ),
        nullable=False,
    )
    grant_source: Mapped[GrantSource] = mapped_column(
        Enum(GrantSource, native_enum=False), nullable=False
    )
    granted_by: Mapped[UUID | None] = mapped_column(
        ForeignKey("user.id", ondelete="SET NULL"), nullable=True
    )
    granted_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    is_deleted: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )

    group: Mapped["UserGroup"] = relationship(
        "UserGroup", back_populates="permission_grants"
    )

    @validates("permission")
    def _validate_permission(self, _key: str, value: Permission) -> Permission:
        if value in Permission.IMPLIED:
            raise ValueError(
                f"{value!r} is an implied permission and cannot be granted directly"
            )
        return value


class OAuthAccount(SQLAlchemyBaseOAuthAccountTableUUID, Base):
    # even an almost empty token from keycloak will not fit the default 1024 bytes
    access_token: Mapped[str] = mapped_column(Text, nullable=False)
    refresh_token: Mapped[str] = mapped_column(Text, nullable=False)
    # The sign-in method that this identity and its tokens belong to. The
    # method row is the statement that the user signs in through the
    # provider: when it goes, this row goes. The auth library finds a link
    # by oauth_name and user_id, so they stay. NULL only until the sign-in
    # that made the row records its method.
    sign_in_method_id: Mapped[int | None] = mapped_column(
        ForeignKey("user_sign_in_method.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )


class UserSignInMethod(Base):
    """One way that a user signed in. The sign-in paths write it, and the
    rules that keep users able to sign in read it. A PASSWORD row means that
    the user knows the password: an account that a provider, a JWT or SAML
    created has a random password and no such row. An SSO row points at its
    provider, also for SAML, which has no oauth_account row. An
    `oauth_account` row holds the provider's identity and tokens for an SSO
    row, and points at it."""

    __tablename__ = "user_sign_in_method"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[UUID] = mapped_column(
        ForeignKey("user.id", ondelete="CASCADE"), nullable=False
    )
    kind: Mapped[SignInMethodKind] = mapped_column(
        Enum(SignInMethodKind, native_enum=False), nullable=False
    )
    # An SSO row has one of the two. A provider delete removes its rows.
    sso_provider_id: Mapped[int | None] = mapped_column(
        ForeignKey("sso_provider.id", ondelete="CASCADE"), nullable=True
    )
    # The oauth_account.oauth_name of a login that has no provider row: the
    # Google login from environment credentials.
    legacy_oauth_name: Mapped[str | None] = mapped_column(String, nullable=True)
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    last_used_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    __table_args__ = (
        Index(
            "uq_user_sign_in_method_kind",
            "user_id",
            "kind",
            unique=True,
            postgresql_where=text(
                "sso_provider_id IS NULL AND legacy_oauth_name IS NULL"
            ),
        ),
        Index(
            "uq_user_sign_in_method_provider",
            "user_id",
            "sso_provider_id",
            unique=True,
            postgresql_where=text("sso_provider_id IS NOT NULL"),
        ),
        Index(
            "uq_user_sign_in_method_legacy_oauth",
            "user_id",
            "legacy_oauth_name",
            unique=True,
            postgresql_where=text("legacy_oauth_name IS NOT NULL"),
        ),
    )


class User(SQLAlchemyBaseUserTableUUID, Base):
    oauth_accounts: Mapped[list[OAuthAccount]] = relationship(
        "OAuthAccount", lazy="joined", cascade="all, delete-orphan"
    )
    account_type: Mapped[AccountType] = mapped_column(
        Enum(AccountType, native_enum=False),
        nullable=False,
        default=AccountType.STANDARD,
        server_default="STANDARD",
    )
    # Per-user Craft override from before Craft was removed. Nothing reads it;
    # the column keeps the stored values.
    craft_enabled: Mapped[bool | None] = mapped_column(
        Boolean, nullable=True, default=None
    )

    # Addresses this user was renamed away from. They still match indexed ACLs
    # that name them, so each one grants access until another identity claims
    # the address.
    prior_emails: Mapped[list[str]] = mapped_column(
        postgresql.ARRAY(String), nullable=False, default=list, server_default="{}"
    )

    # Profile fields, shown in Settings > Account. The user's own settings
    # are in `UserPreferences`.
    # Full name. SCIM provisioning keeps it in sync with the IdP.
    personal_name: Mapped[str | None] = mapped_column(String, nullable=True)
    # The name Onyx calls the user. Only the user sets it.
    preferred_name: Mapped[str | None] = mapped_column(String, nullable=True)
    # Free text. The web app offers a fixed list of work functions plus "Other".
    personal_role: Mapped[str | None] = mapped_column(String, nullable=True)
    # File store id of the profile photo (FileOrigin.USER_PROFILE_IMAGE).
    profile_image_file_id: Mapped[str | None] = mapped_column(String, nullable=True)

    # Eagerly loaded: `UserInfo.from_model` reads this without a session, and a
    # lazy load would fail outright under async.
    pinned_personas: Mapped[list["User__PinnedPersona"]] = relationship(
        "User__PinnedPersona",
        order_by="User__PinnedPersona.display_order",
        cascade="all, delete-orphan",
        lazy="selectin",
    )

    # Every User row load computes the two permission values below in its own
    # SELECT, so a grant or membership change applies on the next load. Bulk
    # loads use SKIP_USER_PERMISSIONS (db/permissions.py) or select only the
    # columns they need. A flush does not expire the values: a flush of the user
    # row in async code would otherwise reload them outside the event loop. A
    # refresh or an expiry reads them again.
    #
    # The sorted, distinct permissions that the user's groups grant. A service
    # account in no group gets write:chat (which implies read:chat): it has no
    # grants to draw chat scope from. Implied permissions expand at read time in
    # get_effective_permissions. The aliases keep the subquery from correlating
    # with a membership table in the outer query.
    @declared_attr
    def effective_permissions(cls) -> Mapped[list[str]]:
        membership = User__UserGroup.__table__.alias("permission_membership")
        grant = PermissionGrant.__table__.alias("permission_source_grant")
        group_grants = (
            select(
                func.jsonb_agg(
                    aggregate_order_by(
                        grant.c.permission.distinct(), grant.c.permission
                    )
                )
            )
            .select_from(
                membership.join(
                    grant,
                    and_(
                        grant.c.group_id == membership.c.user_group_id,
                        grant.c.is_deleted.is_(False),
                    ),
                )
            )
            .where(membership.c.user_id == cls.id)
            .scalar_subquery()
        )
        groupless_service_account = and_(
            cls.account_type == AccountType.SERVICE_ACCOUNT,  # ty: ignore[invalid-argument-type]
            ~exists().where(membership.c.user_id == cls.id),
        )
        return column_property(
            type_coerce(
                func.coalesce(
                    group_grants,
                    case(
                        (
                            groupless_service_account,
                            type_coerce(
                                literal([Permission.WRITE_CHAT.value], PGJSONB),
                                PGJSONB,
                            ),
                        ),
                        else_=text("'[]'::jsonb"),
                    ),
                ),
                PGJSONB,
            ),
            expire_on_flush=False,
        )

    # Whether the user manages any group, default groups included, computed on
    # every User row load like effective_permissions. The managed groups
    # themselves are read live (db/scoped_permissions.py).
    @declared_attr
    def is_group_manager(cls) -> Mapped[bool]:
        membership = User__UserGroup.__table__.alias("manager_membership")
        return column_property(
            exists().where(
                membership.c.user_id == cls.id, membership.c.is_manager.is_(True)
            ),
            expire_on_flush=False,
        )

    @declared_attr
    def knows_password(cls) -> Mapped[bool]:
        """True when the user has a PASSWORD sign-in method. A subquery of the
        user's own SELECT, so it costs no join and no second query."""
        methods = UserSignInMethod.__table__.alias("password_method")
        return column_property(
            exists().where(
                methods.c.user_id == cls.id,
                methods.c.kind == SignInMethodKind.PASSWORD.value,
            ),
            expire_on_flush=False,
        )

    oidc_expiry: Mapped[datetime.datetime] = mapped_column(
        TIMESTAMPAware(timezone=True), nullable=True
    )

    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    # relationships
    credentials: Mapped[list["Credential"]] = relationship(
        "Credential", back_populates="user"
    )
    chat_sessions: Mapped[list["ChatSession"]] = relationship(
        "ChatSession", back_populates="user"
    )

    input_prompts: Mapped[list["InputPrompt"]] = relationship(
        "InputPrompt", back_populates="user"
    )
    # Personas owned by this user
    personas: Mapped[list["Persona"]] = relationship("Persona", back_populates="user")
    # Custom tools created by this user
    custom_tools: Mapped[list["Tool"]] = relationship("Tool", back_populates="user")
    # Notifications for the UI
    notifications: Mapped[list["Notification"]] = relationship(
        "Notification", back_populates="user"
    )
    cc_pairs: Mapped[list["ConnectorCredentialPair"]] = relationship(
        "ConnectorCredentialPair",
        back_populates="creator",
        primaryjoin="User.id == foreign(ConnectorCredentialPair.creator_id)",
    )
    projects: Mapped[list["UserProject"]] = relationship(
        "UserProject", back_populates="user"
    )
    files: Mapped[list["UserFile"]] = relationship("UserFile", back_populates="user")
    memories: Mapped[list["Memory"]] = relationship(
        "Memory",
        back_populates="user",
        cascade="all, delete-orphan",
        order_by="desc(Memory.id)",
    )

    @validates("email")
    def validate_email(self, key: str, value: str) -> str:  # noqa: ARG002
        return value.lower() if value else value

    @property
    def password_configured(self) -> bool:
        """True when the user can use the password features: the user knows
        the password (see UserSignInMethod). A provider link does not take a
        password away."""
        return bool(self.knows_password)

    @property
    def addressed_name(self) -> str | None:
        """The name Onyx calls the user: the preferred name, else the full name."""
        return self.preferred_name or self.personal_name

    @property
    def is_anonymous(self) -> bool:
        """Returns True if this is the anonymous user."""
        return str(self.id) == ANONYMOUS_USER_UUID

    @property
    def live_oauth_token(self) -> str | None:
        """Access token of the link with the latest expiry, across providers.

        A row can hold several links for one provider, one per re-issued
        subject. The relationship has no order, so row position cannot pick
        the live one. A link with no expiry ranks lowest. Ties keep row order.
        Needs fully loaded links: a `load_only` collection lazy-loads each row.
        """
        if not self.oauth_accounts:
            return None
        live: OAuthAccount = max(
            self.oauth_accounts, key=lambda link: link.expires_at or 0
        )
        return live.access_token


class UserPreferences(Base):
    """The settings a user picks for themselves.

    A user has no row until they first save a setting. Until then,
    `fetch_user_preferences` returns each column's `default`. A column's
    `server_default` must give the same value.
    """

    __tablename__ = "user_preferences"

    user_id: Mapped[UUID] = mapped_column(
        ForeignKey("user.id", ondelete="CASCADE"), primary_key=True
    )

    # Formatted as `displayName__provider__modelName`.
    default_model: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Per-user chat defaults. An admin's per-model settings outrank them, see
    # resolve_reasoning_effort and the factory temperature chain.
    # None follows the workspace setting.
    temperature_override_enabled: Mapped[bool | None] = mapped_column(
        Boolean, nullable=True
    )
    temperature_default: Mapped[float | None] = mapped_column(Float, nullable=True)
    reasoning_effort_default: Mapped[ReasoningEffort | None] = mapped_column(
        Enum(
            ReasoningEffort,
            native_enum=False,
            values_callable=lambda x: [e.value for e in x],
        ),
        nullable=True,
    )

    # None = the frontend follows the workspace setting.
    auto_scroll: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    theme_preference: Mapped[ThemePreference | None] = mapped_column(
        Enum(ThemePreference, native_enum=False), nullable=True
    )
    # UI language. None = follow Settings.default_language.
    language: Mapped[str | None] = mapped_column(String, nullable=True)
    chat_background: Mapped[str | None] = mapped_column(String, nullable=True)
    # None follows the workspace theme, field by field.
    theme_base_color: Mapped[str | None] = mapped_column(String(7), nullable=True)
    theme_accent_color: Mapped[str | None] = mapped_column(String(7), nullable=True)
    theme_contrast: Mapped[int | None] = mapped_column(Integer, nullable=True)
    default_app_mode: Mapped[DefaultAppMode] = mapped_column(
        Enum(DefaultAppMode, native_enum=False),
        nullable=False,
        default=DefaultAppMode.CHAT,
        server_default=DefaultAppMode.CHAT.value,
    )
    # The browser that chat's browser tools use: the sandbox's or the user's Chrome.
    default_browser: Mapped[DefaultBrowser] = mapped_column(
        Enum(DefaultBrowser, native_enum=False),
        nullable=False,
        default=DefaultBrowser.SANDBOX,
        server_default=DefaultBrowser.SANDBOX.value,
    )
    interface_font: Mapped[InterfaceFont] = mapped_column(
        Enum(
            InterfaceFont,
            native_enum=False,
            values_callable=lambda x: [e.value for e in x],
        ),
        nullable=False,
        default=InterfaceFont.DEFAULT,
        server_default=InterfaceFont.DEFAULT.value,
    )
    response_font: Mapped[ResponseFont] = mapped_column(
        Enum(
            ResponseFont,
            native_enum=False,
            values_callable=lambda x: [e.value for e in x],
        ),
        nullable=False,
        default=ResponseFont.MATCH,
        server_default=ResponseFont.MATCH.value,
    )
    # Accessibility, in Settings > Appearance.
    motion: Mapped[MotionPreference] = mapped_column(
        Enum(
            MotionPreference,
            native_enum=False,
            values_callable=lambda x: [e.value for e in x],
        ),
        nullable=False,
        default=MotionPreference.SYSTEM,
        server_default=MotionPreference.SYSTEM.value,
    )
    popup_dismissal: Mapped[PopupDismissal] = mapped_column(
        Enum(
            PopupDismissal,
            native_enum=False,
            values_callable=lambda x: [e.value for e in x],
        ),
        nullable=False,
        default=PopupDismissal.AUTO_DISMISS,
        server_default=PopupDismissal.AUTO_DISMISS.value,
    )
    # Off keeps every chat message mounted, so screen readers reach them all.
    dynamic_conversations: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true"
    )

    # Memory settings and instructions are in Settings > Chat Preferences.
    use_memories: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true"
    )
    enable_memory_tool: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true"
    )
    # Offers the past-chat tools (tools/tool_implementations/memory/past_chat_tools.py).
    search_past_chats: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true"
    )
    # Free-text instructions that the chat prompt includes.
    instructions: Mapped[str | None] = mapped_column(Text, nullable=True)

    chosen_assistants: Mapped[list[int] | None] = mapped_column(
        postgresql.JSONB(), nullable=True
    )
    visible_assistants: Mapped[list[int]] = mapped_column(
        postgresql.JSONB(),
        nullable=False,
        default=[],
        server_default=text("'[]'::jsonb"),
    )
    hidden_assistants: Mapped[list[int]] = mapped_column(
        postgresql.JSONB(),
        nullable=False,
        default=[],
        server_default=text("'[]'::jsonb"),
    )

    paste_as_tile: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true"
    )
    interrupt_on_send: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )

    voice_auto_send: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    voice_auto_playback: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    voice_playback_speed: Mapped[float] = mapped_column(
        Float, nullable=False, default=1.0, server_default="1"
    )

    @property
    def chat_defaults(self) -> UserChatDefaults:
        return UserChatDefaults(
            temperature_default=self.temperature_default,
            reasoning_effort_default=self.reasoning_effort_default,
        )


class AccessToken(SQLAlchemyBaseAccessTokenTableUUID, Base):
    pass


class Memory(Base):
    __tablename__ = "memory"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("user.id", ondelete="CASCADE"), nullable=False
    )
    # A file of the user's memory, such as "MEMORY.md" or "projects/onyx.md".
    path: Mapped[str] = mapped_column(Text, nullable=False)
    memory_text: Mapped[str] = mapped_column(Text, nullable=False)
    # The chat that last wrote the file.
    conversation_id: Mapped[UUID | None] = mapped_column(
        PGUUID(as_uuid=True), nullable=True
    )
    message_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    user: Mapped["User"] = relationship("User", back_populates="memories")

    __table_args__ = (Index("uq_memory_user_id_path", "user_id", "path", unique=True),)


class MemoryLineSource(Base):
    """A chat that taught one line of a user's memory file. No chat means the
    daily dream wrote the line."""

    __tablename__ = "memory_line_source"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("user.id", ondelete="CASCADE"), nullable=False
    )
    path: Mapped[str] = mapped_column(Text, nullable=False)
    line: Mapped[str] = mapped_column(Text, nullable=False)
    chat_session_id: Mapped[UUID | None] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("chat_session.id", ondelete="CASCADE"),
        nullable=True,
    )
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    __table_args__ = (Index("ix_memory_line_source_user_path", "user_id", "path"),)


class ApiKey(Base):
    __tablename__ = "api_key"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str | None] = mapped_column(String, nullable=True)
    hashed_api_key: Mapped[str] = mapped_column(String, unique=True)
    api_key_display: Mapped[str] = mapped_column(String, unique=True)
    # the ID of the "user" who represents the access credentials for the API key
    user_id: Mapped[UUID] = mapped_column(ForeignKey("user.id"), nullable=False)
    # the ID of the user who owns the key
    owner_id: Mapped[UUID | None] = mapped_column(ForeignKey("user.id"), nullable=True)
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    # Holds the key to its `api_key__persona` agents. A boolean, not an empty
    # list, so that a key whose last allowed agent is deleted stays restricted.
    restrict_personas: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    # Whether the key can list and search its user's chats. A key that many
    # people share, such as a website widget's, turns it off.
    can_read_chat_history: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )

    # Add this relationship to access the User object via user_id
    user: Mapped["User"] = relationship("User", foreign_keys=[user_id])


class ApiKey__Persona(Base):
    """An agent that a restricted API key can chat with."""

    __tablename__ = "api_key__persona"

    api_key_id: Mapped[int] = mapped_column(
        ForeignKey("api_key.id", ondelete="CASCADE"), primary_key=True
    )
    persona_id: Mapped[int] = mapped_column(
        ForeignKey("persona.id", ondelete="CASCADE"), primary_key=True, index=True
    )


class PersonalAccessToken(Base):
    __tablename__ = "personal_access_token"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String, nullable=False)  # User-provided label
    hashed_token: Mapped[str] = mapped_column(
        String(64), unique=True, nullable=False
    )  # SHA256 = 64 hex chars
    token_display: Mapped[str] = mapped_column(String, nullable=False)

    user_id: Mapped[UUID] = mapped_column(
        ForeignKey("user.id", ondelete="CASCADE"), nullable=False
    )

    expires_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, index=True
    )  # NULL = no expiration. Revocation sets this to NOW() for immediate expiry.

    # Audit fields
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    last_used_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    is_revoked: Mapped[bool] = mapped_column(
        Boolean, server_default=text("false"), nullable=False
    )  # True if user explicitly revoked (vs naturally expired)

    pat_type: Mapped[PatType] = mapped_column(
        Enum(PatType, native_enum=False),
        nullable=False,
        server_default=PatType.USER.value,
    )

    # Permission values this token may exercise; NULL = no restriction (full
    # user access). An empty list grants nothing (fail-closed).
    scopes: Mapped[list[str] | None] = mapped_column(
        postgresql.JSONB(),
        nullable=True,
        default=None,
    )

    user: Mapped["User"] = relationship("User", foreign_keys=[user_id])

    # Indexes for performance
    __table_args__ = (
        Index(
            "ix_pat_user_created", user_id, created_at.desc()
        ),  # Fast user token listing
    )


class OAuthProviderGrant(Base):
    __tablename__ = "oauth_provider_grant"

    id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), primary_key=True, default=uuid4
    )
    user_id: Mapped[UUID] = mapped_column(
        ForeignKey("user.id", ondelete="CASCADE"), nullable=False
    )
    client_id: Mapped[str] = mapped_column(String(2048), nullable=False)
    client_name: Mapped[str] = mapped_column(String(256), nullable=False)
    # NULL for grants created before the host was recorded.
    redirect_host: Mapped[str | None] = mapped_column(
        String(OAUTH_PROVIDER_MAX_HOST_LENGTH)
    )
    resource: Mapped[str] = mapped_column(String(2048), nullable=False)
    scopes: Mapped[list[str]] = mapped_column(postgresql.JSONB(), nullable=False)
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    expires_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, index=True
    )
    revoked_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True)
    )

    __table_args__ = (
        Index("ix_oauth_provider_grant_user_created", "user_id", "created_at"),
    )


class OAuthProviderToken(Base):
    __tablename__ = "oauth_provider_token"

    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    grant_id: Mapped[UUID] = mapped_column(
        ForeignKey("oauth_provider_grant.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    kind: Mapped[Literal["access", "refresh"]] = mapped_column(
        String(7), nullable=False
    )
    expires_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, index=True
    )
    consumed_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True)
    )

    __table_args__ = (
        CheckConstraint(
            "kind IN ('access', 'refresh')", name="ck_oauth_provider_token_kind"
        ),
    )


class Notification(Base):
    __tablename__ = "notification"

    id: Mapped[int] = mapped_column(primary_key=True)
    notif_type: Mapped[NotificationType] = mapped_column(
        Enum(NotificationType, native_enum=False)
    )
    severity: Mapped[NotificationSeverity] = mapped_column(
        Enum(NotificationSeverity, native_enum=False),
        default=NotificationSeverity.INFO,
        server_default=NotificationSeverity.INFO.name,
    )
    user_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("user.id", ondelete="CASCADE"), nullable=True
    )
    dismissed: Mapped[bool] = mapped_column(Boolean, default=False)
    last_shown: Mapped[datetime.datetime] = mapped_column(DateTime(timezone=True))
    first_shown: Mapped[datetime.datetime] = mapped_column(DateTime(timezone=True))
    title: Mapped[str] = mapped_column(String)
    description: Mapped[str | None] = mapped_column(String, nullable=True)

    user: Mapped[User] = relationship("User", back_populates="notifications")
    additional_data: Mapped[dict | None] = mapped_column(
        postgresql.JSONB(), nullable=True
    )

    # Unique constraint ix_notification_user_type_data on (user_id, notif_type, additional_data)
    # ensures notification deduplication for batch inserts. Defined in migration 8405ca81cc83.
    __table_args__ = (
        Index(
            "ix_notification_user_sort",
            "user_id",
            "dismissed",
            desc("first_shown"),
        ),
    )


"""
Association Tables
NOTE: must be at the top since they are referenced by other tables
"""


class Persona__DocumentSet(Base):
    __tablename__ = "persona__document_set"

    persona_id: Mapped[int] = mapped_column(ForeignKey("persona.id"), primary_key=True)
    document_set_id: Mapped[int] = mapped_column(
        ForeignKey("document_set.id"), primary_key=True
    )


class User__PinnedPersona(Base):
    """An agent a user has pinned to their sidebar, and where it sits.

    `display_order` carries the ordering that a JSONB array used to carry by
    position. It is only meaningful within one user and can have gaps.
    """

    __tablename__ = "user__pinned_persona"

    user_id: Mapped[UUID] = mapped_column(
        ForeignKey("user.id", ondelete="CASCADE"), primary_key=True
    )
    persona_id: Mapped[int] = mapped_column(
        ForeignKey("persona.id", ondelete="CASCADE"), primary_key=True
    )
    display_order: Mapped[int] = mapped_column(Integer, nullable=False)


class Persona__User(Base):
    __tablename__ = "persona__user"

    persona_id: Mapped[int] = mapped_column(ForeignKey("persona.id"), primary_key=True)
    user_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("user.id", ondelete="CASCADE"), primary_key=True, nullable=True
    )
    permission: Mapped[PersonaSharePermission] = mapped_column(
        Enum(PersonaSharePermission, native_enum=False),
        nullable=False,
        default=PersonaSharePermission.VIEWER,
        server_default=PersonaSharePermission.VIEWER.value,
    )

    user: Mapped["User | None"] = relationship("User")


class DocumentSet__User(Base):
    __tablename__ = "document_set__user"

    document_set_id: Mapped[int] = mapped_column(
        ForeignKey("document_set.id"), primary_key=True
    )
    user_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("user.id", ondelete="CASCADE"), primary_key=True, nullable=True
    )


class DocumentSet__ConnectorCredentialPair(Base):
    __tablename__ = "document_set__connector_credential_pair"

    document_set_id: Mapped[int] = mapped_column(
        ForeignKey("document_set.id"), primary_key=True
    )
    connector_credential_pair_id: Mapped[int] = mapped_column(
        ForeignKey("connector_credential_pair.id"), primary_key=True
    )
    # if `True`, then is part of the current state of the document set
    # if `False`, then is a part of the prior state of the document set
    # rows with `is_current=False` should be deleted when the document
    # set is updated and should not exist for a given document set if
    # `DocumentSet.is_up_to_date == True`
    is_current: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
        primary_key=True,
    )

    document_set: Mapped["DocumentSet"] = relationship("DocumentSet")


class DocumentSet__Connector(Base):
    """A document set that links a personal index template. Each user pair of
    the template joins the set."""

    __tablename__ = "document_set__connector"

    document_set_id: Mapped[int] = mapped_column(
        ForeignKey("document_set.id", ondelete="CASCADE"), primary_key=True
    )
    connector_id: Mapped[int] = mapped_column(
        ForeignKey("connector.id", ondelete="CASCADE"), primary_key=True
    )
    # Same meaning as DocumentSet__ConnectorCredentialPair.is_current.
    is_current: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
        primary_key=True,
    )


class ChatMessage__SearchDoc(Base):
    __tablename__ = "chat_message__search_doc"

    chat_message_id: Mapped[int] = mapped_column(
        ForeignKey("chat_message.id", ondelete="CASCADE"), primary_key=True
    )
    search_doc_id: Mapped[int] = mapped_column(
        ForeignKey("search_doc.id", ondelete="CASCADE"), primary_key=True
    )


class ToolCall__SearchDoc(Base):
    __tablename__ = "tool_call__search_doc"

    tool_call_id: Mapped[int] = mapped_column(
        ForeignKey("tool_call.id", ondelete="CASCADE"), primary_key=True
    )
    search_doc_id: Mapped[int] = mapped_column(
        ForeignKey("search_doc.id", ondelete="CASCADE"), primary_key=True
    )
    # The order the tool call returned this doc in. Rows saved before the
    # column existed have none.
    position: Mapped[int | None] = mapped_column(Integer, nullable=True)


class Document__Tag(Base):
    __tablename__ = "document__tag"

    document_id: Mapped[str] = mapped_column(
        ForeignKey("document.id"), primary_key=True
    )
    tag_id: Mapped[int] = mapped_column(
        ForeignKey("tag.id"), primary_key=True, index=True
    )


class Persona__Tool(Base):
    """An entry in this table represents a tool that is **available** to a persona.
    It does NOT necessarily mean that the tool is actually usable to the persona.

    For example, a persona may have the image generation tool attached to it, even though
    the image generation tool is not set up / enabled. In this case, the tool should not
    show up in the UI for the persona + it should not be usable by the persona in chat.
    """

    __tablename__ = "persona__tool"

    persona_id: Mapped[int] = mapped_column(
        ForeignKey("persona.id", ondelete="CASCADE"), primary_key=True
    )
    tool_id: Mapped[int] = mapped_column(
        ForeignKey("tool.id", ondelete="CASCADE"), primary_key=True
    )


class StandardAnswer__StandardAnswerCategory(Base):
    __tablename__ = "standard_answer__standard_answer_category"

    standard_answer_id: Mapped[int] = mapped_column(
        ForeignKey("standard_answer.id"), primary_key=True
    )
    standard_answer_category_id: Mapped[int] = mapped_column(
        ForeignKey("standard_answer_category.id"), primary_key=True
    )


class SlackChannelConfig__StandardAnswerCategory(Base):
    __tablename__ = "slack_channel_config__standard_answer_category"

    slack_channel_config_id: Mapped[int] = mapped_column(
        ForeignKey("slack_channel_config.id"), primary_key=True
    )
    standard_answer_category_id: Mapped[int] = mapped_column(
        ForeignKey("standard_answer_category.id"), primary_key=True
    )


class ChatMessage__StandardAnswer(Base):
    __tablename__ = "chat_message__standard_answer"

    chat_message_id: Mapped[int] = mapped_column(
        ForeignKey("chat_message.id", ondelete="CASCADE"), primary_key=True
    )
    standard_answer_id: Mapped[int] = mapped_column(
        ForeignKey("standard_answer.id"), primary_key=True
    )


"""
Documents/Indexing Tables
"""


class ConnectorCredentialPair(Base):
    """Connectors and Credentials can have a many-to-many relationship
    I.e. A Confluence Connector may have multiple admin users who can run it with their own credentials
    I.e. An admin user may use the same credential to index multiple Confluence Spaces
    """

    __tablename__ = "connector_credential_pair"
    # The target of the data-access rows' (cc_pair_id, access_type) foreign key,
    # which pins those rows to group access types.
    __table_args__ = (
        UniqueConstraint(
            "id", "access_type", name="uq_connector_credential_pair_id_access_type"
        ),
        # Personal index. The access filters read only access_type, so a user
        # or content pair must stay PERSONAL whichever code path edits it.
        CheckConstraint(
            "role = 'STANDARD' OR access_type = 'PERSONAL'",
            name="ck_cc_pair_role_personal",
        ),
        # One live user pair per (template, user) and per credential. Two
        # connect requests can race, so only the database can keep this.
        # A pair in DELETING does not count, so the user can connect again
        # while the old pair is deleted.
        Index(
            "uq_cc_pair_user_per_connector",
            "connector_id",
            "creator_id",
            unique=True,
            postgresql_where=text("role = 'USER' AND status <> 'DELETING'"),
        ),
        Index(
            "uq_cc_pair_user_credential",
            "credential_id",
            unique=True,
            postgresql_where=text("role = 'USER' AND status <> 'DELETING'"),
        ),
        Index(
            "uq_cc_pair_content_per_connector",
            "connector_id",
            unique=True,
            postgresql_where=text("role = 'CONTENT' AND status <> 'DELETING'"),
        ),
        Index("ix_cc_pair_connector_role", "connector_id", "role"),
    )
    # NOTE: this `id` column has to use `Sequence` instead of `autoincrement=True`
    # due to some SQLAlchemy quirks + this not being a primary key column
    id: Mapped[int] = mapped_column(
        Integer,
        Sequence("connector_credential_pair_id_seq"),
        unique=True,
        nullable=False,
    )
    name: Mapped[str] = mapped_column(String, nullable=False)
    status: Mapped[ConnectorCredentialPairStatus] = mapped_column(
        Enum(ConnectorCredentialPairStatus, native_enum=False), nullable=False
    )
    # this is separate from the `status` above, since a connector can be `INITIAL_INDEXING`, `ACTIVE`,
    # or `PAUSED` and still be in a repeated error state.
    in_repeated_error_state: Mapped[bool] = mapped_column(Boolean, default=False)
    connector_id: Mapped[int] = mapped_column(
        ForeignKey("connector.id"), primary_key=True
    )

    deletion_failure_message: Mapped[str | None] = mapped_column(String, nullable=True)

    credential_id: Mapped[int] = mapped_column(
        ForeignKey("credential.id"), primary_key=True
    )
    # controls whether the documents indexed by this CC pair are visible to all
    # or if they are only visible to those with that are given explicit access
    # (e.g. via owning the credential or being a part of a group that is given access)
    access_type: Mapped[AccessType] = mapped_column(
        Enum(AccessType, native_enum=False), nullable=False
    )

    # special info needed for the auto-sync feature. The exact structure depends on the

    # source type (defined in the connector's `source` field)
    # E.g. for google_drive perm sync:
    # {"customer_id": "123567", "company_domain": "@onyx.app"}
    auto_sync_options: Mapped[dict[str, Any] | None] = mapped_column(
        postgresql.JSONB(), nullable=True
    )
    last_time_perm_sync: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_time_external_group_sync: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # Time finished, not used for calculating backend jobs which uses time started (created)
    last_successful_index_time: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )

    # last successful prune
    last_pruned: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, index=True
    )

    # last successful hierarchy fetch
    last_time_hierarchy_fetch: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    total_docs_indexed: Mapped[int] = mapped_column(Integer, default=0)

    indexing_trigger: Mapped[IndexingMode | None] = mapped_column(
        Enum(IndexingMode, native_enum=False), nullable=True
    )

    # A pending prune the pruning beat runs once, even without prune_freq.
    # Cleared only by a prune dispatched after this time was set.
    prune_requested_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # A pending prune to request once a full re-index on the current search
    # settings succeeds. While set, every new attempt there is a full re-index.
    prune_after_reindex_requested_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # A full re-index an edit requested. While set, every new attempt on the
    # current search settings is a full re-index. Cleared when one succeeds.
    full_reindex_requested_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # Set when the pair enters a perm-synced access type. While set, the pair
    # grants no access at query time and the restricted guard hides its
    # documents. Cleared once its permissions are in the document index.
    perm_sync_pending_since: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # An admin started indexing despite the hold its connector checks put on
    # the first attempt. It outranks a check run started before it.
    indexing_hold_released_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # Backfills an applied edit requested, oldest first. The indexing beat
    # creates one at a time while the pair is ACTIVE and has no active attempt,
    # and keeps each request until an attempt of it succeeds.
    pending_backfills: Mapped[list[PendingBackfill]] = mapped_column(
        PydanticListType(PendingBackfill),
        nullable=False,
        default=list,
        server_default=text("'[]'::jsonb"),
    )
    # True after a complete index run linked the pair's hierarchy nodes. Before
    # that, the first link of a parent does not show that the parent is new
    # (a pair from a version that stored no links has none), so it queues no
    # backfill.
    hierarchy_nodes_linked: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )

    # Determines how documents are processed after fetching:
    # REGULAR: Full pipeline (chunk → embed → document index)
    # FILE_SYSTEM: Write to file system only (for CLI agent sandbox)
    processing_mode: Mapped[ProcessingMode] = mapped_column(
        Enum(ProcessingMode, native_enum=False),
        nullable=False,
        default=ProcessingMode.REGULAR,
        server_default="REGULAR",
    )

    # Personal index. Kept on the pair, not read from the connector's
    # pairing_mode: the partial unique indexes and the access filters must tell
    # a user pair from a PERSONAL pair an admin made, without a join.
    role: Mapped[CCPairRole] = mapped_column(
        Enum(CCPairRole, native_enum=False),
        nullable=False,
        default=CCPairRole.STANDARD,
        server_default=CCPairRole.STANDARD.name,
    )
    # User pair only: the user chose "Hide from chat". The retrieval re-check
    # drops chunks whose only grant is this pair, with no source call.
    hidden_from_chat: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )

    connector: Mapped["Connector"] = relationship(
        "Connector", back_populates="credentials"
    )
    credential: Mapped["Credential"] = relationship(
        "Credential", back_populates="connectors"
    )
    document_sets: Mapped[list["DocumentSet"]] = relationship(
        "DocumentSet",
        secondary=DocumentSet__ConnectorCredentialPair.__table__,
        primaryjoin=(
            (DocumentSet__ConnectorCredentialPair.connector_credential_pair_id == id)
            & (DocumentSet__ConnectorCredentialPair.is_current.is_(True))
        ),
        back_populates="connector_credential_pairs",
        overlaps="document_set",
    )
    index_attempts: Mapped[list["IndexAttempt"]] = relationship(
        "IndexAttempt", back_populates="connector_credential_pair"
    )

    # the user id of the user that created this cc pair
    creator_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("user.id", ondelete="SET NULL"), nullable=True
    )
    creator: Mapped["User"] = relationship(
        "User",
        back_populates="cc_pairs",
        primaryjoin="foreign(ConnectorCredentialPair.creator_id) == remote(User.id)",
    )

    background_errors: Mapped[list["BackgroundError"]] = relationship(
        "BackgroundError", back_populates="cc_pair", cascade="all, delete-orphan"
    )


class HierarchyNode(Base):
    """
    Represents a structural node in a connected source's hierarchy.
    Examples: folders, drives, spaces, projects, channels.

    Stores hierarchy structure WITH permission information, using the same
    permission model as Documents (external_user_emails, external_user_group_ids,
    is_public). This enables user-scoped hierarchy browsing in the UI.

    Some hierarchy nodes (e.g., Confluence pages) can also be documents.
    In these cases, `document_id` will be set.
    """

    __tablename__ = "hierarchy_node"

    # Primary key - Integer for simplicity
    id: Mapped[int] = mapped_column(Integer, primary_key=True)

    # Raw identifier from the source system
    # e.g., "1h7uWUR2BYZjtMfEXFt43tauj-Gp36DTPtwnsNuA665I" for Google Drive
    # For SOURCE nodes, this is the source name (e.g., "google_drive")
    raw_node_id: Mapped[str] = mapped_column(String, nullable=False)

    # Human-readable name for display
    # e.g., "Engineering", "Q4 Planning", "Google Drive"
    display_name: Mapped[str] = mapped_column(String, nullable=False)

    # Link to view this node in the source system
    link: Mapped[str | None] = mapped_column(NullFilteredString, nullable=True)

    # Source type (google_drive, confluence, etc.)
    source: Mapped[DocumentSource] = mapped_column(
        Enum(DocumentSource, native_enum=False), nullable=False
    )

    # What kind of structural node this is
    node_type: Mapped[HierarchyNodeType] = mapped_column(
        Enum(HierarchyNodeType, native_enum=False), nullable=False
    )

    # ============= PERMISSION FIELDS (same pattern as Document) =============
    # Email addresses of external users with access to this node in the source system
    external_user_emails: Mapped[list[str] | None] = mapped_column(
        postgresql.ARRAY(String), nullable=True
    )
    # External group IDs with access (prefixed by source type)
    external_user_group_ids: Mapped[list[str] | None] = mapped_column(
        postgresql.ARRAY(String), nullable=True
    )
    # Whether this node is publicly accessible (org-wide or world-public)
    # SOURCE nodes are always public. Other nodes get this from source permissions.
    is_public: Mapped[bool] = mapped_column(Boolean, default=False)
    # ==========================================================================

    # Foreign keys
    # For hierarchy nodes that are also documents (e.g., Confluence pages)
    # SET NULL when document is deleted - node can exist without its document
    document_id: Mapped[str | None] = mapped_column(
        ForeignKey("document.id", ondelete="SET NULL"), nullable=True, index=True
    )

    # Self-referential FK for tree structure
    # SET NULL when parent is deleted - orphan children for cleanup via pruning
    parent_id: Mapped[int | None] = mapped_column(
        ForeignKey("hierarchy_node.id", ondelete="SET NULL"), nullable=True, index=True
    )

    # Relationships
    document: Mapped["Document | None"] = relationship(
        "Document", back_populates="hierarchy_node", foreign_keys=[document_id]
    )
    parent: Mapped["HierarchyNode | None"] = relationship(
        "HierarchyNode", remote_side=[id], back_populates="children"
    )
    children: Mapped[list["HierarchyNode"]] = relationship(
        "HierarchyNode", back_populates="parent", passive_deletes=True
    )
    child_documents: Mapped[list["Document"]] = relationship(
        "Document",
        back_populates="parent_hierarchy_node",
        foreign_keys="Document.parent_hierarchy_node_id",
        passive_deletes=True,
    )
    # Personas that have this hierarchy node attached for scoped search
    personas: Mapped[list["Persona"]] = relationship(
        "Persona",
        secondary="persona__hierarchy_node",
        back_populates="hierarchy_nodes",
        viewonly=True,
    )

    __table_args__ = (
        # Unique constraint: same raw_node_id + source should not exist twice
        UniqueConstraint(
            "raw_node_id", "source", name="uq_hierarchy_node_raw_id_source"
        ),
        Index("ix_hierarchy_node_source_type", source, node_type),
    )


class Document(Base):
    __tablename__ = "document"
    # NOTE: if more sensitive data is added here for display, make sure to add user/group permission

    # this should correspond to the ID of the document
    # (as is passed around in Onyx)
    id: Mapped[str] = mapped_column(NullFilteredString, primary_key=True)
    from_ingestion_api: Mapped[bool] = mapped_column(
        Boolean, default=False, nullable=True
    )
    # 0 for neutral, positive for mostly endorse, negative for mostly reject
    boost: Mapped[int] = mapped_column(Integer, default=DEFAULT_BOOST)
    hidden: Mapped[bool] = mapped_column(Boolean, default=False)
    semantic_id: Mapped[str] = mapped_column(NullFilteredString)
    # First Section's link
    link: Mapped[str | None] = mapped_column(NullFilteredString, nullable=True)
    file_id: Mapped[str | None] = mapped_column(String, nullable=True)
    # As the source reports them. Null for sources that report neither and for
    # documents not re-indexed since the source started reporting them.
    source_mime_type: Mapped[str | None] = mapped_column(String, nullable=True)
    source_size_bytes: Mapped[int | None] = mapped_column(BigInteger, nullable=True)

    # The updated time is also used as a measure of the last successful state of the doc
    # pulled from the source (to help skip reindexing already updated docs in case of
    # connector retries)
    # TODO: rename this column because it conflates the time of the source doc
    # with the local last modified time of the doc and any associated metadata
    # it should just be the server timestamp of the source doc
    doc_updated_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    # Source creation time. Null for docs indexed before this column.
    doc_created_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    # Number of chunks in the document (in the document index)
    # Only null for documents indexed prior to this change
    chunk_count: Mapped[int | None] = mapped_column(Integer, nullable=True)

    # MD5 hash of title + section text at last successful index.
    # Used to skip re-indexing when content hasn't changed.
    # Null for documents indexed before this column was added.
    content_hash: Mapped[str | None] = mapped_column(String, nullable=True)

    # last time any document-index-relevant row metadata or the doc changed.
    # does not include last_synced
    last_modified: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=False, index=True, default=func.now()
    )

    # last successful sync to the document index
    last_synced: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, index=True
    )

    # True when a metadata sync hit PRESENT but the doc wasn't in FUTURE yet
    # (reindex port). Cleared once a later sync reaches FUTURE; the swap waits on these.
    secondary_only_sync_pending: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    # The following are not attached to User because the account/email may not be known
    # within Onyx
    # Something like the document creator
    primary_owners: Mapped[list[str] | None] = mapped_column(
        postgresql.ARRAY(String), nullable=True
    )
    secondary_owners: Mapped[list[str] | None] = mapped_column(
        postgresql.ARRAY(String), nullable=True
    )
    # Permission sync columns
    # Email addresses are saved at the document level for externally synced permissions
    # This is becuase the normal flow of assigning permissions is through the cc_pair
    # doesn't apply here
    external_user_emails: Mapped[list[str] | None] = mapped_column(
        postgresql.ARRAY(String), nullable=True
    )
    # These group ids have been prefixed by the source type
    external_user_group_ids: Mapped[list[str] | None] = mapped_column(
        postgresql.ARRAY(String), nullable=True
    )
    is_public: Mapped[bool] = mapped_column(Boolean, default=False)

    # Reference to parent hierarchy node (the folder/space containing this doc)
    # If None, document's hierarchy position is unknown or connector doesn't support hierarchy
    # SET NULL when hierarchy node is deleted - document should not be blocked by node deletion
    parent_hierarchy_node_id: Mapped[int | None] = mapped_column(
        ForeignKey("hierarchy_node.id", ondelete="SET NULL"), nullable=True, index=True
    )

    # tables for the knowledge graph data
    kg_stage: Mapped[KGStage] = mapped_column(
        Enum(KGStage, native_enum=False),
        comment="Status of knowledge graph extraction for this document",
        index=True,
    )

    kg_processing_time: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    retrieval_feedbacks: Mapped[list["DocumentRetrievalFeedback"]] = relationship(
        "DocumentRetrievalFeedback", back_populates="document"
    )

    doc_metadata: Mapped[dict[str, Any] | None] = mapped_column(
        postgresql.JSONB(), nullable=True, default=None
    )
    tags = relationship(
        "Tag",
        secondary=Document__Tag.__table__,
        back_populates="documents",
    )

    # Relationship to parent hierarchy node (the folder/space containing this doc)
    parent_hierarchy_node: Mapped["HierarchyNode | None"] = relationship(
        "HierarchyNode",
        back_populates="child_documents",
        foreign_keys=[parent_hierarchy_node_id],
    )

    # For documents that ARE hierarchy nodes (e.g., Confluence pages with children)
    hierarchy_node: Mapped["HierarchyNode | None"] = relationship(
        "HierarchyNode",
        back_populates="document",
        foreign_keys="HierarchyNode.document_id",
        passive_deletes=True,
    )
    # Personas that have this document directly attached for scoped search
    attached_personas: Mapped[list["Persona"]] = relationship(
        "Persona",
        secondary="persona__document",
        back_populates="attached_documents",
        viewonly=True,
    )

    __table_args__ = (
        Index(
            "ix_document_needs_sync",
            "id",
            postgresql_where=text("last_modified > last_synced OR last_synced IS NULL"),
        ),
        # for the reindex-port swap criterion sweep
        Index(
            "ix_document_secondary_only_sync_pending",
            "id",
            postgresql_where=text("secondary_only_sync_pending IS TRUE"),
        ),
        # Date filters and the newest-first keyset order of the postgres_query tool.
        Index(
            "ix_document_doc_updated_at_id",
            doc_updated_at.desc().nulls_last(),
            id.desc(),
        ),
        # Group sync finds the documents of a group whose public access changed.
        Index(
            "ix_document_external_user_group_ids",
            "external_user_group_ids",
            postgresql_using="gin",
        ),
    )


class KGEntityType(Base):
    __tablename__ = "kg_entity_type"

    # Primary identifier
    id_name: Mapped[str] = mapped_column(String, primary_key=True, nullable=False)

    description: Mapped[str | None] = mapped_column(NullFilteredString, nullable=True)

    grounding: Mapped[str] = mapped_column(
        NullFilteredString, nullable=False, index=False
    )

    attributes: Mapped[dict | None] = mapped_column(
        postgresql.JSONB,
        nullable=True,
        default=dict,
        server_default="{}",
        comment="Filtering based on document attribute",
    )

    @property
    def parsed_attributes(self) -> KGEntityTypeAttributes:
        if self.attributes is None:
            return KGEntityTypeAttributes()

        try:
            return KGEntityTypeAttributes(**self.attributes)
        except ValidationError:
            return KGEntityTypeAttributes()

    occurrences: Mapped[int] = mapped_column(Integer, nullable=False, default=1)

    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)

    deep_extraction: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False
    )

    # Tracking fields
    time_updated: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
    )
    time_created: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    grounded_source_name: Mapped[str | None] = mapped_column(
        NullFilteredString, nullable=True, index=False
    )

    entity_values: Mapped[list[str]] = mapped_column(
        postgresql.ARRAY(String), nullable=True, default=None
    )

    clustering: Mapped[dict] = mapped_column(
        postgresql.JSONB,
        nullable=False,
        default=dict,
        server_default="{}",
        comment="Clustering information for this entity type",
    )


class KGRelationshipType(Base):
    __tablename__ = "kg_relationship_type"

    # Primary identifier
    id_name: Mapped[str] = mapped_column(
        NullFilteredString,
        primary_key=True,
        nullable=False,
    )

    name: Mapped[str] = mapped_column(NullFilteredString, nullable=False)

    source_entity_type_id_name: Mapped[str] = mapped_column(
        NullFilteredString,
        ForeignKey("kg_entity_type.id_name"),
        nullable=False,
    )

    target_entity_type_id_name: Mapped[str] = mapped_column(
        NullFilteredString,
        ForeignKey("kg_entity_type.id_name"),
        nullable=False,
    )

    definition: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        comment="Whether this relationship type represents a definition",
    )

    clustering: Mapped[dict] = mapped_column(
        postgresql.JSONB,
        nullable=False,
        default=dict,
        server_default="{}",
        comment="Clustering information for this relationship type",
    )

    type: Mapped[str] = mapped_column(NullFilteredString, nullable=False)

    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)

    occurrences: Mapped[int] = mapped_column(Integer, nullable=False, default=1)

    # Tracking fields
    time_updated: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
    )
    time_created: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    # Relationships to EntityType
    source_type: Mapped["KGEntityType"] = relationship(
        "KGEntityType",
        foreign_keys=[source_entity_type_id_name],
        backref="source_relationship_type",
    )
    target_type: Mapped["KGEntityType"] = relationship(
        "KGEntityType",
        foreign_keys=[target_entity_type_id_name],
        backref="target_relationship_type",
    )


class KGRelationshipTypeExtractionStaging(Base):
    __tablename__ = "kg_relationship_type_extraction_staging"

    # Primary identifier
    id_name: Mapped[str] = mapped_column(
        NullFilteredString,
        primary_key=True,
        nullable=False,
    )

    name: Mapped[str] = mapped_column(NullFilteredString, nullable=False)

    source_entity_type_id_name: Mapped[str] = mapped_column(
        NullFilteredString,
        ForeignKey("kg_entity_type.id_name"),
        nullable=False,
    )

    target_entity_type_id_name: Mapped[str] = mapped_column(
        NullFilteredString,
        ForeignKey("kg_entity_type.id_name"),
        nullable=False,
    )

    definition: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        comment="Whether this relationship type represents a definition",
    )

    clustering: Mapped[dict] = mapped_column(
        postgresql.JSONB,
        nullable=False,
        default=dict,
        server_default="{}",
        comment="Clustering information for this relationship type",
    )

    type: Mapped[str] = mapped_column(NullFilteredString, nullable=False)

    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)

    occurrences: Mapped[int] = mapped_column(Integer, nullable=False, default=1)

    transferred: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
    )

    # Tracking fields
    time_created: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    # Relationships to EntityType
    source_type: Mapped["KGEntityType"] = relationship(
        "KGEntityType",
        foreign_keys=[source_entity_type_id_name],
        backref="source_relationship_type_staging",
    )
    target_type: Mapped["KGEntityType"] = relationship(
        "KGEntityType",
        foreign_keys=[target_entity_type_id_name],
        backref="target_relationship_type_staging",
    )


class KGEntity(Base):
    __tablename__ = "kg_entity"

    # Primary identifier
    id_name: Mapped[str] = mapped_column(NullFilteredString, primary_key=True)

    # Basic entity information
    name: Mapped[str] = mapped_column(NullFilteredString, nullable=False)
    entity_key: Mapped[str] = mapped_column(NullFilteredString, nullable=True)
    parent_key: Mapped[str | None] = mapped_column(NullFilteredString, nullable=True)

    name_trigrams: Mapped[list[str]] = mapped_column(
        postgresql.ARRAY(String(3)),
        nullable=True,
    )

    attributes: Mapped[dict] = mapped_column(
        postgresql.JSONB,
        nullable=False,
        default=dict,
        server_default="{}",
        comment="Attributes for this entity",
    )

    document_id: Mapped[str | None] = mapped_column(NullFilteredString, nullable=True)

    alternative_names: Mapped[list[str]] = mapped_column(
        postgresql.ARRAY(String), nullable=False, default=list
    )

    # Reference to KGEntityType
    entity_type_id_name: Mapped[str] = mapped_column(
        NullFilteredString,
        ForeignKey("kg_entity_type.id_name"),
        nullable=False,
    )

    # Relationship to KGEntityType
    entity_type: Mapped["KGEntityType"] = relationship("KGEntityType", backref="entity")

    description: Mapped[str | None] = mapped_column(String, nullable=True)

    keywords: Mapped[list[str]] = mapped_column(
        postgresql.ARRAY(String), nullable=False, default=list
    )

    occurrences: Mapped[int] = mapped_column(Integer, nullable=False, default=1)

    # Access control
    acl: Mapped[list[str]] = mapped_column(
        postgresql.ARRAY(String), nullable=False, default=list
    )

    # Boosts - using JSON for flexibility
    boosts: Mapped[dict] = mapped_column(postgresql.JSONB, nullable=False, default=dict)

    event_time: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        comment="Time of the event being processed",
    )

    # Tracking fields
    time_updated: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
    )
    time_created: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class KGEntityExtractionStaging(Base):
    __tablename__ = "kg_entity_extraction_staging"

    # Primary identifier
    id_name: Mapped[str] = mapped_column(
        NullFilteredString,
        primary_key=True,
        nullable=False,
    )

    # Basic entity information
    name: Mapped[str] = mapped_column(NullFilteredString, nullable=False)

    attributes: Mapped[dict] = mapped_column(
        postgresql.JSONB,
        nullable=False,
        default=dict,
        server_default="{}",
        comment="Attributes for this entity",
    )

    document_id: Mapped[str | None] = mapped_column(NullFilteredString, nullable=True)

    alternative_names: Mapped[list[str]] = mapped_column(
        postgresql.ARRAY(String), nullable=False, default=list
    )

    # Reference to KGEntityType
    entity_type_id_name: Mapped[str] = mapped_column(
        NullFilteredString,
        ForeignKey("kg_entity_type.id_name"),
        nullable=False,
    )

    # Relationship to KGEntityType
    entity_type: Mapped["KGEntityType"] = relationship(
        "KGEntityType", backref="entity_staging"
    )

    description: Mapped[str | None] = mapped_column(String, nullable=True)

    keywords: Mapped[list[str]] = mapped_column(
        postgresql.ARRAY(String), nullable=False, default=list
    )

    occurrences: Mapped[int] = mapped_column(Integer, nullable=False, default=1)

    # Access control
    acl: Mapped[list[str]] = mapped_column(
        postgresql.ARRAY(String), nullable=False, default=list
    )

    # Boosts - using JSON for flexibility
    boosts: Mapped[dict] = mapped_column(postgresql.JSONB, nullable=False, default=dict)

    transferred_id_name: Mapped[str | None] = mapped_column(
        NullFilteredString,
        nullable=True,
    )

    # Parent Child Information
    entity_key: Mapped[str] = mapped_column(NullFilteredString, nullable=True)
    parent_key: Mapped[str | None] = mapped_column(NullFilteredString, nullable=True)

    event_time: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        comment="Time of the event being processed",
    )

    # Tracking fields
    time_created: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class KGRelationship(Base):
    __tablename__ = "kg_relationship"

    # Primary identifier - now part of composite key
    id_name: Mapped[str] = mapped_column(
        NullFilteredString,
        nullable=False,
    )

    source_document: Mapped[str | None] = mapped_column(
        NullFilteredString, ForeignKey("document.id"), nullable=True
    )

    # Source and target nodes (foreign keys to Entity table)
    source_node: Mapped[str] = mapped_column(
        NullFilteredString, ForeignKey("kg_entity.id_name"), nullable=False
    )

    target_node: Mapped[str] = mapped_column(
        NullFilteredString, ForeignKey("kg_entity.id_name"), nullable=False
    )

    source_node_type: Mapped[str] = mapped_column(
        NullFilteredString,
        ForeignKey("kg_entity_type.id_name"),
        nullable=False,
    )

    target_node_type: Mapped[str] = mapped_column(
        NullFilteredString,
        ForeignKey("kg_entity_type.id_name"),
        nullable=False,
    )

    # Relationship type
    type: Mapped[str] = mapped_column(NullFilteredString, nullable=False)

    # Add new relationship type reference
    relationship_type_id_name: Mapped[str] = mapped_column(
        NullFilteredString,
        ForeignKey("kg_relationship_type.id_name"),
        nullable=False,
    )

    # Add the SQLAlchemy relationship property
    relationship_type: Mapped["KGRelationshipType"] = relationship(
        "KGRelationshipType", backref="relationship"
    )

    occurrences: Mapped[int] = mapped_column(Integer, nullable=False, default=1)

    # Tracking fields
    time_updated: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
    )
    time_created: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    # Relationships to Entity table
    source: Mapped["KGEntity"] = relationship("KGEntity", foreign_keys=[source_node])
    target: Mapped["KGEntity"] = relationship("KGEntity", foreign_keys=[target_node])
    document: Mapped["Document"] = relationship(
        "Document", foreign_keys=[source_document]
    )

    __table_args__ = (
        # Composite primary key
        PrimaryKeyConstraint("id_name", "source_document"),
        # Ensure unique relationships between nodes of a specific type
        UniqueConstraint(
            "source_node",
            "target_node",
            "type",
            name="uq_kg_relationship_source_target_type",
        ),
    )


class KGRelationshipExtractionStaging(Base):
    __tablename__ = "kg_relationship_extraction_staging"

    # Primary identifier - now part of composite key
    id_name: Mapped[str] = mapped_column(
        NullFilteredString,
        nullable=False,
    )

    source_document: Mapped[str | None] = mapped_column(
        NullFilteredString, ForeignKey("document.id"), nullable=True
    )

    # Source and target nodes (foreign keys to Entity table)
    source_node: Mapped[str] = mapped_column(
        NullFilteredString,
        ForeignKey("kg_entity_extraction_staging.id_name"),
        nullable=False,
    )

    target_node: Mapped[str] = mapped_column(
        NullFilteredString,
        ForeignKey("kg_entity_extraction_staging.id_name"),
        nullable=False,
    )

    source_node_type: Mapped[str] = mapped_column(
        NullFilteredString,
        ForeignKey("kg_entity_type.id_name"),
        nullable=False,
    )

    target_node_type: Mapped[str] = mapped_column(
        NullFilteredString,
        ForeignKey("kg_entity_type.id_name"),
        nullable=False,
    )

    # Relationship type
    type: Mapped[str] = mapped_column(NullFilteredString, nullable=False)

    # Add new relationship type reference
    relationship_type_id_name: Mapped[str] = mapped_column(
        NullFilteredString,
        ForeignKey("kg_relationship_type_extraction_staging.id_name"),
        nullable=False,
    )

    # Add the SQLAlchemy relationship property
    relationship_type: Mapped["KGRelationshipTypeExtractionStaging"] = relationship(
        "KGRelationshipTypeExtractionStaging", backref="relationship_staging"
    )

    occurrences: Mapped[int] = mapped_column(Integer, nullable=False, default=1)

    transferred: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
    )

    # Tracking fields
    time_created: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    # Relationships to Entity table
    source: Mapped["KGEntityExtractionStaging"] = relationship(
        "KGEntityExtractionStaging", foreign_keys=[source_node]
    )
    target: Mapped["KGEntityExtractionStaging"] = relationship(
        "KGEntityExtractionStaging", foreign_keys=[target_node]
    )
    document: Mapped["Document"] = relationship(
        "Document", foreign_keys=[source_document]
    )

    __table_args__ = (
        # Composite primary key
        PrimaryKeyConstraint("id_name", "source_document"),
        # Ensure unique relationships between nodes of a specific type
        UniqueConstraint(
            "source_node",
            "target_node",
            "type",
            name="uq_kg_relationship_source_target_type",
        ),
    )


class KGTerm(Base):
    __tablename__ = "kg_term"

    # Make id_term the primary key
    id_term: Mapped[str] = mapped_column(
        NullFilteredString, primary_key=True, nullable=False
    )

    # List of entity types this term applies to
    entity_types: Mapped[list[str]] = mapped_column(
        postgresql.ARRAY(String), nullable=False, default=list
    )

    # Tracking fields
    time_updated: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
    )
    time_created: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class ChunkStats(Base):
    __tablename__ = "chunk_stats"
    # NOTE: if more sensitive data is added here for display, make sure to add user/group permission

    # this should correspond to the ID of the document
    # (as is passed around in Onyx)x
    id: Mapped[str] = mapped_column(
        NullFilteredString,
        primary_key=True,
        default=lambda context: (
            f"{context.get_current_parameters()['document_id']}__{context.get_current_parameters()['chunk_in_doc_id']}"
        ),
    )

    # Reference to parent document
    document_id: Mapped[str] = mapped_column(
        NullFilteredString, ForeignKey("document.id"), nullable=False, index=True
    )

    chunk_in_doc_id: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
    )

    information_content_boost: Mapped[float | None] = mapped_column(
        Float, nullable=True
    )

    last_modified: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=False, index=True, default=func.now()
    )
    last_synced: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, index=True
    )

    __table_args__ = (
        Index(
            "ix_chunk_sync_status",
            last_modified,
            last_synced,
        ),
        UniqueConstraint(
            "document_id", "chunk_in_doc_id", name="uq_chunk_stats_doc_chunk"
        ),
    )


class Tag(Base):
    __tablename__ = "tag"

    id: Mapped[int] = mapped_column(primary_key=True)
    tag_key: Mapped[str] = mapped_column(String)
    tag_value: Mapped[str] = mapped_column(String)
    source: Mapped[DocumentSource] = mapped_column(
        Enum(DocumentSource, native_enum=False)
    )
    is_list: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)

    documents = relationship(
        "Document",
        secondary=Document__Tag.__table__,
        back_populates="tags",
    )

    __table_args__ = (
        UniqueConstraint(
            "tag_key",
            "tag_value",
            "source",
            "is_list",
            name="_tag_key_value_source_list_uc",
        ),
    )


class Connector(Base):
    __tablename__ = "connector"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String)
    source: Mapped[DocumentSource] = mapped_column(
        Enum(DocumentSource, native_enum=False)
    )
    input_type = mapped_column(Enum(InputType, native_enum=False))
    connector_specific_config: Mapped[dict[str, Any]] = mapped_column(
        postgresql.JSONB()
    )
    indexing_start: Mapped[datetime.datetime | None] = mapped_column(
        DateTime, nullable=True
    )

    kg_processing_enabled: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        comment="Whether this connector should extract knowledge graph entities",
    )

    kg_coverage_days: Mapped[int | None] = mapped_column(Integer, nullable=True)

    refresh_freq: Mapped[int | None] = mapped_column(Integer, nullable=True)
    prune_freq: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Seconds between scheduled runs of each pair's connector checks. None
    # means the checks run only on request.
    check_freq: Mapped[int | None] = mapped_column(Integer, nullable=True)
    time_created: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    time_updated: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    # Personal index. PER_USER makes the connector a template: one user pair
    # for each connected user. Fixed at creation.
    pairing_mode: Mapped[PairingMode] = mapped_column(
        Enum(PairingMode, native_enum=False),
        nullable=False,
        default=PairingMode.SINGLE,
        server_default=PairingMode.SINGLE.name,
    )
    # The integration whose user connections the template's user pairs read.
    integration_id: Mapped[int | None] = mapped_column(
        ForeignKey("integration.id", ondelete="RESTRICT"), nullable=True
    )
    # Template only: users may connect, and the template shows in the member
    # directory.
    connect_enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    # Template only: every user with access to the integration may connect.
    # Else only members of the groups in connector__connect_group.
    connect_public: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    # SYNC connectors only: search checks synced grants with the source.
    search_time_check: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    # Seconds between listing-only runs of user pairs. None means one day.
    relist_freq: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Template only: an admin deleted it. The deletion task deletes the row
    # when its last pair goes. A template without it stays with no pairs.
    deleting_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    __table_args__ = (
        # Many writers edit connector rows (edit plan apply, connector routes)
        # without knowing about templates, so the database keeps these rules.
        CheckConstraint(
            "pairing_mode <> 'PER_USER' OR integration_id IS NOT NULL",
            name="ck_connector_per_user_integration",
        ),
        CheckConstraint(
            "NOT search_time_check OR integration_id IS NOT NULL",
            name="ck_connector_search_time_check_integration",
        ),
        Index(
            "ix_connector_integration_id",
            "integration_id",
            postgresql_where=text("integration_id IS NOT NULL"),
        ),
    )

    credentials: Mapped[list["ConnectorCredentialPair"]] = relationship(
        "ConnectorCredentialPair",
        back_populates="connector",
        cascade="all, delete-orphan",
    )
    documents_by_connector: Mapped[list["DocumentByConnectorCredentialPair"]] = (
        relationship(
            "DocumentByConnectorCredentialPair",
            back_populates="connector",
            passive_deletes=True,
        )
    )

    # synchronize this validation logic with RefreshFrequencySchema etc on front end
    # until we have a centralized validation schema

    # TODO(rkuo): experiment with SQLAlchemy validators rather than manual checks
    # https://docs.sqlalchemy.org/en/20/orm/mapped_attributes.html
    def validate_refresh_freq(self) -> None:
        if self.refresh_freq is not None:
            if self.refresh_freq < 60:
                raise ValueError(
                    "refresh_freq must be greater than or equal to 1 minute."
                )

    def validate_prune_freq(self) -> None:
        if self.prune_freq is not None:
            if self.prune_freq < 300:
                raise ValueError(
                    "prune_freq must be greater than or equal to 5 minutes."
                )

    def validate_check_freq(self) -> None:
        if self.check_freq is not None:
            if self.check_freq < 300:
                raise ValueError(
                    "check_freq must be greater than or equal to 5 minutes."
                )


class Credential(Base):
    __tablename__ = "credential"

    name: Mapped[str] = mapped_column(String, nullable=True)

    source: Mapped[DocumentSource] = mapped_column(
        Enum(DocumentSource, native_enum=False)
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    credential_json: Mapped[SensitiveValue[dict[str, Any]] | None] = mapped_column(
        EncryptedJson()
    )
    user_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("user.id", ondelete="CASCADE"), nullable=True
    )
    # if `true`, then all Admins will have access to the credential
    admin_public: Mapped[bool] = mapped_column(Boolean, default=True)
    time_created: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    time_updated: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    curator_public: Mapped[bool] = mapped_column(Boolean, default=False)
    # A new account in a connector form, not yet saved with a connector. Only
    # its owner sees it; creating the connector clears the flag, and a
    # periodic task deletes drafts that were left behind.
    is_draft: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=text("false")
    )
    # Personal index: the user's grant that a user pair reads its token from.
    # credential_json stays None. SET NULL, not CASCADE: several code paths
    # delete a connection row, and a cascade would delete the credential under
    # its pair. With SET NULL the pair stays and shows a credential error, and
    # a reconnect links the same credential to the new connection.
    integration_connection_id: Mapped[int | None] = mapped_column(
        ForeignKey("integration_connection.id", ondelete="SET NULL"), nullable=True
    )

    connectors: Mapped[list["ConnectorCredentialPair"]] = relationship(
        "ConnectorCredentialPair",
        back_populates="credential",
        cascade="all, delete-orphan",
    )
    documents_by_credential: Mapped[list["DocumentByConnectorCredentialPair"]] = (
        relationship(
            "DocumentByConnectorCredentialPair",
            back_populates="credential",
            passive_deletes=True,
        )
    )

    user: Mapped[User | None] = relationship("User", back_populates="credentials")

    __table_args__ = (
        Index(
            "ix_credential_draft_time_updated",
            "time_updated",
            postgresql_where=text("is_draft"),
        ),
        Index(
            "ix_credential_integration_connection_id",
            "integration_connection_id",
            postgresql_where=text("integration_connection_id IS NOT NULL"),
        ),
    )


class CredentialCapabilityReportRow(Base):
    """Latest capability-check report per (credential, connector-scope).

    One config-less credential-time row (``connector_id`` NULL) plus one row per
    attached connector; latest-only upsert semantics are enforced by the two
    partial unique indexes. ``report`` holds the last COMPLETED report so it
    stays readable while a re-run is RUNNING.
    """

    __tablename__ = "credential_capability_report"

    id: Mapped[int] = mapped_column(primary_key=True)
    credential_id: Mapped[int] = mapped_column(
        ForeignKey("credential.id", ondelete="CASCADE"), nullable=False, index=True
    )
    # NULL marks the config-less credential-time report.
    connector_id: Mapped[int | None] = mapped_column(
        ForeignKey("connector.id", ondelete="CASCADE"), nullable=True
    )
    # Denormalized for support queries by source.
    source: Mapped[DocumentSource] = mapped_column(
        Enum(DocumentSource, native_enum=False), nullable=False
    )
    # sha256 of the canonical config JSON the report ran with; staleness signal
    # for connector-scoped reports.
    connector_config_hash: Mapped[str | None] = mapped_column(String, nullable=True)
    # What initiated the run this row reflects (last write wins).
    trigger: Mapped[CapabilityCheckTrigger] = mapped_column(
        Enum(CapabilityCheckTrigger, native_enum=False), nullable=False
    )
    # Serialized ``CredentialCapabilityReport``; None until a run completes.
    report: Mapped[dict[str, Any] | None] = mapped_column(
        postgresql.JSONB(), nullable=True
    )
    run_status: Mapped[CapabilityReportRunStatus] = mapped_column(
        Enum(CapabilityReportRunStatus, native_enum=False), nullable=False
    )
    run_started_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # When the RUNNING mark expires; the worker renews it as checks finish.
    # Read only while RUNNING, where NULL (a pre-migration mark) is expired.
    run_deadline_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # The run attempt owning the lifecycle mark; the task's terminal writes are
    # fenced on it. NULL: no attempt owns the row (recorder writes, legacy
    # rows), which no fenced write can match. Never searched on, so no index.
    run_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), nullable=True)
    time_created: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    time_updated: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (
        Index(
            "uq_capability_report_connector_scope",
            "credential_id",
            "connector_id",
            unique=True,
            postgresql_where=text("connector_id IS NOT NULL"),
        ),
        Index(
            "uq_capability_report_credential_scope",
            "credential_id",
            unique=True,
            postgresql_where=text("connector_id IS NULL"),
        ),
    )


class CapabilityCheckRun(Base):
    """One run of a scope's capability checks, kept after the report row moves
    on. Rows are written by the same lifecycle as the report row and keyed on
    its ``run_id``, so a superseded run never lands on a later row."""

    __tablename__ = "capability_check_run"

    id: Mapped[int] = mapped_column(primary_key=True)
    credential_id: Mapped[int] = mapped_column(
        ForeignKey("credential.id", ondelete="CASCADE"), nullable=False
    )
    # NULL for a config-less credential-time run.
    connector_id: Mapped[int | None] = mapped_column(
        ForeignKey("connector.id", ondelete="CASCADE"), nullable=True
    )
    run_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), nullable=False, unique=True
    )
    trigger: Mapped[CapabilityCheckTrigger] = mapped_column(
        Enum(CapabilityCheckTrigger, native_enum=False), nullable=False
    )
    status: Mapped[CapabilityCheckRunStatus] = mapped_column(
        Enum(CapabilityCheckRunStatus, native_enum=False), nullable=False
    )
    # The serialized ``CredentialCapabilityReport`` this run produced; None
    # until it completes.
    report: Mapped[dict[str, Any] | None] = mapped_column(
        postgresql.JSONB(), nullable=True
    )
    # Why the run never produced a report.
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    time_created: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    time_finished: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    __table_args__ = (
        Index(
            "ix_capability_check_run_scope_time",
            "credential_id",
            "connector_id",
            "time_created",
        ),
        # Serves the cascade when a connector is deleted.
        Index("ix_capability_check_run_connector_id", "connector_id"),
    )


class FederatedConnector(Base):
    __tablename__ = "federated_connector"

    id: Mapped[int] = mapped_column(primary_key=True)
    source: Mapped[FederatedConnectorSource] = mapped_column(
        Enum(FederatedConnectorSource, native_enum=False)
    )
    credentials: Mapped[SensitiveValue[dict[str, Any]] | None] = mapped_column(
        EncryptedJson(), nullable=False
    )
    config: Mapped[dict[str, Any]] = mapped_column(
        postgresql.JSONB(), default=dict, nullable=False, server_default="{}"
    )

    oauth_tokens: Mapped[list["FederatedConnectorOAuthToken"]] = relationship(
        "FederatedConnectorOAuthToken",
        back_populates="federated_connector",
        cascade="all, delete-orphan",
    )
    document_sets: Mapped[list["FederatedConnector__DocumentSet"]] = relationship(
        "FederatedConnector__DocumentSet",
        back_populates="federated_connector",
        cascade="all, delete-orphan",
    )


class FederatedConnectorOAuthToken(Base):
    __tablename__ = "federated_connector_oauth_token"

    id: Mapped[int] = mapped_column(primary_key=True)
    federated_connector_id: Mapped[int] = mapped_column(
        ForeignKey("federated_connector.id", ondelete="CASCADE"), nullable=False
    )
    user_id: Mapped[UUID] = mapped_column(
        ForeignKey("user.id", ondelete="CASCADE"), nullable=False
    )
    token: Mapped[SensitiveValue[str] | None] = mapped_column(
        EncryptedString(), nullable=False
    )
    expires_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime, nullable=True
    )

    federated_connector: Mapped["FederatedConnector"] = relationship(
        "FederatedConnector", back_populates="oauth_tokens"
    )
    user: Mapped["User"] = relationship("User")


class FederatedConnector__DocumentSet(Base):
    __tablename__ = "federated_connector__document_set"

    id: Mapped[int] = mapped_column(primary_key=True)
    federated_connector_id: Mapped[int] = mapped_column(
        ForeignKey("federated_connector.id", ondelete="CASCADE"), nullable=False
    )
    document_set_id: Mapped[int] = mapped_column(
        ForeignKey("document_set.id", ondelete="CASCADE"), nullable=False
    )
    # unique per source type. Validated before insertion.
    entities: Mapped[dict[str, Any]] = mapped_column(postgresql.JSONB(), nullable=False)

    federated_connector: Mapped["FederatedConnector"] = relationship(
        "FederatedConnector", back_populates="document_sets"
    )
    document_set: Mapped["DocumentSet"] = relationship(
        "DocumentSet", back_populates="federated_connectors"
    )

    __table_args__ = (
        UniqueConstraint(
            "federated_connector_id",
            "document_set_id",
            name="uq_federated_connector_document_set",
        ),
    )


class SearchSettings(Base):
    __tablename__ = "search_settings"

    id: Mapped[int] = mapped_column(primary_key=True)
    model_name: Mapped[str] = mapped_column(String)
    model_dim: Mapped[int] = mapped_column(Integer)
    normalize: Mapped[bool] = mapped_column(Boolean)
    query_prefix: Mapped[str | None] = mapped_column(String, nullable=True)
    passage_prefix: Mapped[str | None] = mapped_column(String, nullable=True)

    status: Mapped[IndexModelStatus] = mapped_column(
        Enum(IndexModelStatus, native_enum=False)
    )
    index_name: Mapped[str] = mapped_column(String)
    provider_type: Mapped[EmbeddingProvider | None] = mapped_column(
        ForeignKey("embedding_provider.provider_type"), nullable=True
    )

    # Type of switchover to perform when switching embedding models
    # REINDEX: waits for all connectors to complete
    # ACTIVE_ONLY: waits for only non-paused connectors to complete
    # INSTANT: swaps immediately without waiting
    switchover_type: Mapped[SwitchoverType] = mapped_column(
        Enum(SwitchoverType, native_enum=False), default=SwitchoverType.REINDEX
    )

    # Reindex "port" flow gate. When True, this FUTURE is filled by porting
    # chunks from PRESENT (re-embedded) instead of re-running every connector.
    use_port_flow: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )

    # Set by an INSTANT port-flow swap to the now-PAST index the port keeps
    # backfilling from after promotion; cleared once the backfill completes.
    port_backfill_source_id: Mapped[int | None] = mapped_column(
        ForeignKey("search_settings.id", ondelete="SET NULL"), nullable=True
    )

    # Old-index reclamation (see reclaim helpers in db/search_settings.py).
    # NULL = not reclaim-tracked; set to PENDING at reindex submit on the current
    # PRESENT (the future PAST). The length matches migration ca7cc9a98a6b.
    reclaim_status: Mapped[IndexReclaimStatus | None] = mapped_column(
        IndexReclaimStatusType(64), nullable=True
    )
    # Soak anchor: when the index stopped being read (port drained), NOT swap time —
    # so INSTANT backfills (which read PAST post-swap) anchor correctly.
    reclaim_stopped_reading_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # Consecutive failures on the current step; drives BLOCKED.
    reclaim_attempts: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    reclaim_last_error: Mapped[str | None] = mapped_column(String, nullable=True)
    # Consented not-ported cc_pairs to delete once the port completes. Re-validated
    # at fire time (only those still INVALID/PAUSED are deleted).
    pending_cc_pair_deletions: Mapped[list[int] | None] = mapped_column(
        postgresql.ARRAY(Integer), nullable=True
    )

    # OpenSearch scalar quantization of the vector fields. Part of the index
    # mapping, so it is fixed for the life of this row's index.
    vector_quantization: Mapped[VectorQuantization] = mapped_column(
        Enum(VectorQuantization, native_enum=False),
        nullable=False,
        default=VectorQuantization.NONE,
        server_default=VectorQuantization.NONE.name,
    )

    # can be used to reduce dimensionality of vectors and save memory with
    # a small performance hit. More details in the `Reducing embedding dimensions`
    # section here:
    # https://platform.openai.com/docs/guides/embeddings#embedding-models
    # If not specified, will just use the model_dim without any reduction.
    # NOTE: this is only currently available for OpenAI models
    reduced_dimension: Mapped[int | None] = mapped_column(Integer, nullable=True)

    # Mini and Large Chunks (large chunk also checks for model max context)
    multipass_indexing: Mapped[bool] = mapped_column(Boolean, default=True)

    # Contextual RAG
    enable_contextual_rag: Mapped[bool] = mapped_column(Boolean, default=False)

    # Contextual RAG LLM — FK to model_configuration (replaces deprecated string columns)
    contextual_rag_model_configuration_id: Mapped[int | None] = mapped_column(
        ForeignKey("model_configuration.id", ondelete="SET NULL"), nullable=True
    )

    cloud_provider: Mapped["CloudEmbeddingProvider"] = relationship(
        "CloudEmbeddingProvider",
        back_populates="search_settings",
        foreign_keys=[provider_type],
    )

    index_attempts: Mapped[list["IndexAttempt"]] = relationship(
        "IndexAttempt", back_populates="search_settings"
    )

    __table_args__ = (
        Index(
            "ix_embedding_model_present_unique",
            "status",
            unique=True,
            postgresql_where=(status == IndexModelStatus.PRESENT),
        ),
        Index(
            "ix_embedding_model_future_unique",
            "status",
            unique=True,
            postgresql_where=(status == IndexModelStatus.FUTURE),
        ),
        # Scan predicate for the reclaim beat task: PAST rows still needing cleanup.
        Index(
            "ix_search_settings_reclaimable",
            "reclaim_status",
            postgresql_where=(status == IndexModelStatus.PAST),
        ),
    )

    def __repr__(self) -> str:
        return f"<EmbeddingModel(model_name='{self.model_name}', status='{self.status}',\
          cloud_provider='{self.cloud_provider.provider_type if self.cloud_provider else 'None'}')>"

    @property
    def api_version(self) -> str | None:
        return (
            self.cloud_provider.api_version if self.cloud_provider is not None else None
        )

    @property
    def deployment_name(self) -> str | None:
        return (
            self.cloud_provider.deployment_name
            if self.cloud_provider is not None
            else None
        )

    @property
    def api_url(self) -> str | None:
        return self.cloud_provider.api_url if self.cloud_provider is not None else None

    @property
    def api_key(self) -> str | None:
        if self.cloud_provider is None or self.cloud_provider.api_key is None:
            return None
        return self.cloud_provider.api_key.get_value(apply_mask=False)

    @property
    def large_chunks_enabled(self) -> bool:
        """
        Given multipass usage and an embedder, decides whether large chunks are allowed
        based on model/provider constraints.
        """
        # Only local models that support a larger context are from Nomic
        # Cohere does not support larger contexts (they recommend not going above ~512 tokens)
        return SearchSettings.can_use_large_chunks(
            self.multipass_indexing, self.model_name, self.provider_type
        )

    @property
    def final_embedding_dim(self) -> int:
        return self.reduced_dimension or self.model_dim

    @staticmethod
    def can_use_large_chunks(
        multipass: bool, model_name: str, provider_type: EmbeddingProvider | None
    ) -> bool:
        """
        Given multipass usage and an embedder, decides whether large chunks are allowed
        based on model/provider constraints.
        """
        # Only local models that support a larger context are from Nomic
        # Cohere does not support larger contexts (they recommend not going above ~512 tokens)
        return (
            multipass
            and model_name.startswith("nomic-ai")
            and provider_type != EmbeddingProvider.COHERE
        )


class TargetedReindexJob(Base):
    """
    One row per user-initiated reindex request. Gives the FE a stable handle
    to poll for aggregate status across a request that may span multiple
    `(cc_pair, search_settings)` tuples. The per-doc work list lives in
    `targeted_reindex_job_target`.
    """

    __tablename__ = "targeted_reindex_job"

    id: Mapped[int] = mapped_column(primary_key=True)
    requested_by_user_id: Mapped[UUID | None] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("user.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    requested_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
        index=True,
    )
    status: Mapped[IndexingStatus] = mapped_column(
        Enum(IndexingStatus, native_enum=False),
        nullable=False,
        default=IndexingStatus.NOT_STARTED,
        index=True,
    )
    # Pre-allocated celery task UUID. Written before `apply_async` so the
    # stale-job validator can clean up if enqueue fails after INSERT, and so
    # cancellation has a handle to revoke.
    celery_task_id: Mapped[str | None] = mapped_column(Text, nullable=True)

    resolved_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    still_failing_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    skipped_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )

    # Snapshot of resolved error rows captured at completion. Outlives later
    # cleanup of the underlying `index_attempt_errors` rows.
    resolved_summary: Mapped[list[dict[str, Any]]] = mapped_column(
        PGJSONB, nullable=False, default=list, server_default="[]"
    )

    completed_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    targets: Mapped[list["TargetedReindexJobTarget"]] = relationship(
        "TargetedReindexJobTarget",
        back_populates="job",
        cascade="all, delete-orphan",
    )
    index_attempts: Mapped[list["IndexAttempt"]] = relationship(
        "IndexAttempt",
        back_populates="targeted_reindex_job",
        primaryjoin="TargetedReindexJob.id == IndexAttempt.targeted_reindex_job_id",
    )


class TargetedReindexJobTarget(Base):
    """
    One row per doc a reindex job will touch. Separate table (not JSONB on
    the job) so each row can FK to its source `IndexAttemptError` for clean
    resolution tracking and FK to its `cc_pair` for cascade cleanup. NULL
    `source_error_id` means an arbitrary reindex with no failure context.
    """

    __tablename__ = "targeted_reindex_job_target"

    targeted_reindex_job_id: Mapped[int] = mapped_column(
        ForeignKey("targeted_reindex_job.id", ondelete="CASCADE"),
        primary_key=True,
    )
    cc_pair_id: Mapped[int] = mapped_column(
        ForeignKey("connector_credential_pair.id", ondelete="CASCADE"),
        primary_key=True,
    )
    document_id: Mapped[str] = mapped_column(Text, primary_key=True)
    source_error_id: Mapped[int | None] = mapped_column(
        ForeignKey("index_attempt_errors.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )

    __table_args__ = (
        Index(
            "ix_targeted_reindex_job_target_cc_pair_doc",
            "cc_pair_id",
            "document_id",
        ),
    )

    job: Mapped["TargetedReindexJob"] = relationship(
        "TargetedReindexJob", back_populates="targets"
    )
    source_error: Mapped["IndexAttemptError | None"] = relationship(
        "IndexAttemptError",
        primaryjoin="TargetedReindexJobTarget.source_error_id == IndexAttemptError.id",
    )


class IndexAttempt(Base):
    """
    Represents an attempt to index a group of 0 or more documents from a
    source. For example, a single pull from Google Drive, a single event from
    slack event API, or a single website crawl.
    """

    __tablename__ = "index_attempt"

    id: Mapped[int] = mapped_column(primary_key=True)

    connector_credential_pair_id: Mapped[int] = mapped_column(
        ForeignKey("connector_credential_pair.id"),
        nullable=False,
        index=True,
    )

    # Some index attempts that run from beginning will still have this as False
    # This is only for attempts that are explicitly marked as from the start via
    # the run once API
    from_beginning: Mapped[bool] = mapped_column(Boolean)
    # NULL on full-run attempts. Set on synthetic attempts spawned by a
    # targeted reindex; links back to the `targeted_reindex_job` row.
    # Consumer query sites that only care about full runs filter
    # `WHERE targeted_reindex_job_id IS NULL`.
    targeted_reindex_job_id: Mapped[int | None] = mapped_column(
        ForeignKey("targeted_reindex_job.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    targeted_reindex_job: Mapped["TargetedReindexJob | None"] = relationship(
        "TargetedReindexJob",
        back_populates="index_attempts",
        primaryjoin="IndexAttempt.targeted_reindex_job_id == TargetedReindexJob.id",
    )
    # Marks the synthetic seed attempt for the reindex port's FUTURE poll cursor
    # (not a connector run).
    is_synthetic_seed: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    # A one-off run over the fixed window poll_range_start..poll_range_end,
    # set at creation. It is a full run for concurrency, but stays out of the
    # incremental cursor, checkpoint reuse, and the pair's status and schedule.
    is_backfill: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    # The config a backfill runs with in place of the connector's saved config
    # (e.g. a config limited to newly included items). NULL runs the saved config.
    connector_config_override: Mapped[dict[str, Any] | None] = mapped_column(
        postgresql.JSONB(), nullable=True
    )
    # The hierarchy parents a backfill is limited to (e.g. Slack channels new
    # on the pair), copied from its request at creation. NULL runs the whole
    # scope.
    backfill_parent_raw_node_ids: Mapped[list[str] | None] = mapped_column(
        postgresql.JSONB(), nullable=True
    )
    # The pair's prune_after_reindex_requested_at this full re-index serves,
    # copied at creation. Success turns it into a prune request.
    prune_after_reindex_requested_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # The pair's full_reindex_requested_at this full re-index serves, copied at
    # creation. Success clears it on the pair.
    full_reindex_requested_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    status: Mapped[IndexingStatus] = mapped_column(
        Enum(IndexingStatus, native_enum=False, index=True)
    )
    # The two below may be slightly out of sync if user switches Embedding Model
    new_docs_indexed: Mapped[int | None] = mapped_column(Integer, default=0)
    total_docs_indexed: Mapped[int | None] = mapped_column(Integer, default=0)
    docs_removed_from_index: Mapped[int | None] = mapped_column(Integer, default=0)
    # only filled if status = "failed"
    error_msg: Mapped[str | None] = mapped_column(Text, default=None)
    # only filled if status = "failed" AND an unhandled exception caused the failure
    full_exception_trace: Mapped[str | None] = mapped_column(Text, default=None)
    # Nullable because in the past, we didn't allow swapping out embedding models live
    search_settings_id: Mapped[int] = mapped_column(
        ForeignKey("search_settings.id", ondelete="SET NULL"),
        nullable=True,
    )

    # for polling connectors, the start and end time of the poll window
    # will be set when the index attempt starts
    poll_range_start: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, default=None
    )
    poll_range_end: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, default=None
    )

    # Points to the last checkpoint that was saved for this run. The pointer here
    # can be taken to the FileStore to grab the actual checkpoint value
    checkpoint_pointer: Mapped[str | None] = mapped_column(String, nullable=True)
    # sha256 of the connector config this attempt ran with (see
    # compute_connector_config_hash). A later attempt does not reuse this
    # attempt's checkpoint or poll window if the hashes differ. NULL on attempts
    # created before this column existed; a NULL hash never blocks reuse.
    connector_config_hash: Mapped[str | None] = mapped_column(String, nullable=True)

    # Database-based coordination fields (replacing Redis fencing)
    celery_task_id: Mapped[str | None] = mapped_column(String, nullable=True)
    cancellation_requested: Mapped[bool] = mapped_column(Boolean, default=False)

    # Batch coordination fields
    # Once this is set, docfetching has completed
    total_batches: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # batches that are fully indexed (i.e. have completed docfetching and docprocessing)
    completed_batches: Mapped[int] = mapped_column(Integer, default=0)
    # Stub batches whose conversion failed as a whole (conversion stage only).
    total_failures_batch_level: Mapped[int] = mapped_column(Integer, default=0)
    total_chunks: Mapped[int] = mapped_column(Integer, default=0)

    # True when docfetching lists stub batches for the conversion stage.
    uses_conversion_stage: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    # Conversion stage counters. Stub batch numbers are dense from the
    # attempt's first number (0, or above the batches a resumed attempt took
    # over): numbers below `stored` exist, numbers below `sent` went to
    # conversion, and `converted` counts those that became document batches.
    stub_batches_stored: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0"
    )
    stub_batches_sent: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0"
    )
    stub_batches_converted: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0"
    )

    # Documents that the lister listed, and those it dropped because the
    # stored document has the same modified time and size.
    stubs_listed: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    stubs_skipped: Mapped[int] = mapped_column(Integer, default=0, server_default="0")

    # The last task that sent stub batches to conversion, and when. The
    # watchdog checks this task before it decides that the chain is broken.
    last_dispatch_task_id: Mapped[str | None] = mapped_column(String, nullable=True)
    last_dispatch_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    # Progress tracking for stall detection
    last_progress_time: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_batches_completed_count: Mapped[int] = mapped_column(Integer, default=0)

    # Heartbeat tracking for worker liveness detection
    heartbeat_counter: Mapped[int] = mapped_column(Integer, default=0)
    last_heartbeat_value: Mapped[int] = mapped_column(Integer, default=0)
    last_heartbeat_time: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    time_created: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        index=True,
    )
    # when the actual indexing run began
    # NOTE: will use the api_server clock rather than DB server clock
    time_started: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )
    time_updated: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
    )
    # When the attempt reached a final status. Unset on attempts that finished
    # before this column existed, and on attempts that a bulk update ended.
    # `end_time` covers both.
    time_finished: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    connector_credential_pair: Mapped[ConnectorCredentialPair] = relationship(
        "ConnectorCredentialPair", back_populates="index_attempts"
    )

    search_settings: Mapped[SearchSettings | None] = relationship(
        "SearchSettings", back_populates="index_attempts"
    )

    error_rows = relationship(
        "IndexAttemptError",
        back_populates="index_attempt",
        cascade="all, delete-orphan",
        foreign_keys="IndexAttemptError.index_attempt_id",
    )

    stage_metrics: Mapped[list["IndexAttemptStageMetric"]] = relationship(
        "IndexAttemptStageMetric",
        back_populates="index_attempt",
        cascade="all, delete-orphan",
    )

    __table_args__ = (
        Index(
            "ix_index_attempt_latest_for_connector_credential_pair",
            "connector_credential_pair_id",
            "time_created",
        ),
        Index(
            "ix_index_attempt_ccpair_search_settings_time_updated",
            "connector_credential_pair_id",
            "search_settings_id",
            desc("time_updated"),
            unique=False,
        ),
        Index(
            "ix_index_attempt_cc_pair_settings_poll",
            "connector_credential_pair_id",
            "search_settings_id",
            "status",
            desc("time_updated"),
        ),
        # NEW: Index for coordination queries
        Index(
            "ix_index_attempt_active_coordination",
            "connector_credential_pair_id",
            "search_settings_id",
            "status",
        ),
    )

    def __repr__(self) -> str:
        return (
            f"<IndexAttempt(id={self.id!r}, "
            f"status={self.status!r}, "
            f"error_msg={self.error_msg!r})>"
            f"time_created={self.time_created!r}, "
            f"time_updated={self.time_updated!r}, "
        )

    def is_finished(self) -> bool:
        return self.status.is_terminal()

    @hybrid_property
    def end_time(self) -> datetime.datetime | None:
        """When a finished attempt ended, or None while it runs. An attempt without
        `time_finished` ends at its last heartbeat check, else its start, else its
        creation. Never `time_updated`: checkpoint cleanup updates finished
        attempts days later."""
        if not self.is_finished():
            return None
        return (
            self.time_finished
            or self.last_heartbeat_time
            or self.time_started
            or self.time_created
        )

    @end_time.inplace.expression
    @classmethod
    def _end_time_expression(cls) -> ColumnElement[datetime.datetime | None]:
        return case(
            (
                cls.status.in_(
                    [status for status in IndexingStatus if status.is_terminal()]
                ),
                func.coalesce(
                    cls.time_finished,
                    cls.last_heartbeat_time,
                    cls.time_started,
                    cls.time_created,
                ),
            )
        )


class PortAttempt(Base):
    """One attempt to port a cc_pair's chunks from PRESENT into the FUTURE index,
    re-embedding under FUTURE settings. Doc-id cursor, distinct from IndexAttempt."""

    __tablename__ = "port_attempt"

    id: Mapped[int] = mapped_column(primary_key=True)

    # exactly one of cc_pair_id / port_user_id is set (see ck_..._exactly_one_scope)
    cc_pair_id: Mapped[int | None] = mapped_column(
        ForeignKey("connector_credential_pair.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )
    port_user_id: Mapped[UUID | None] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("user.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )
    search_settings_id: Mapped[int] = mapped_column(  # the FUTURE settings
        ForeignKey("search_settings.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )

    status: Mapped[PortAttemptStatus] = mapped_column(
        Enum(PortAttemptStatus, native_enum=False, name="portattemptstatus"),
        nullable=False,
        default=PortAttemptStatus.NOT_STARTED,
        index=True,
    )

    # Resume cursor: last Document.id ported, committed per batch.
    last_processed_doc_id: Mapped[str | None] = mapped_column(String, nullable=True)
    # Upper bound (max Document.id for the cc_pair at attempt creation) so the port
    # covers the backlog as of start and never chases docs added during the run —
    # those are the FUTURE poll's job. Null = unbounded (legacy attempts).
    up_to_doc_id: Mapped[str | None] = mapped_column(String, nullable=True)
    docs_ported: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )

    # Bumped after every batch commit; the stall watchdog fails stale attempts.
    last_progress_time: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    # Non-terminal cancel request: the port stays active (waiter keeps blocking)
    # until the task acks by going CANCELED itself, after its last write.
    cancel_requested: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )

    # only filled if status = FAILED (failure reason, including any traceback)
    error_msg: Mapped[str | None] = mapped_column(Text, nullable=True, default=None)

    celery_task_id: Mapped[str | None] = mapped_column(String, nullable=True)

    time_created: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), index=True
    )
    time_started: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, default=None
    )
    time_updated: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
    time_completed: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, default=None
    )

    connector_credential_pair: Mapped["ConnectorCredentialPair | None"] = relationship(
        "ConnectorCredentialPair"
    )
    search_settings: Mapped["SearchSettings"] = relationship("SearchSettings")

    __table_args__ = (
        CheckConstraint(
            "num_nonnulls(cc_pair_id, port_user_id) = 1",
            name="ck_port_attempt_exactly_one_scope",
        ),
        # one active attempt per (cc_pair, FUTURE); scoped to non-NULL cc_pair so
        # user rows (NULLs are distinct in PG) don't collide here — hence the
        # separate user index below.
        Index(
            "ix_port_attempt_active_unique",
            "cc_pair_id",
            "search_settings_id",
            unique=True,
            postgresql_where=text(
                "status IN ('NOT_STARTED', 'IN_PROGRESS') AND cc_pair_id IS NOT NULL"
            ),
        ),
        Index(
            "ix_port_attempt_active_unique_user",
            "port_user_id",
            "search_settings_id",
            unique=True,
            postgresql_where=text(
                "status IN ('NOT_STARTED', 'IN_PROGRESS') AND port_user_id IS NOT NULL"
            ),
        ),
    )

    def is_finished(self) -> bool:
        return self.status.is_terminal()


class PortOrphanCandidate(Base):
    """A doc deleted while a port was filling a target index, possibly resurrected there
    by a racing create-only copy. The sweep deletes only the chunks the port itself wrote
    (written_by_port) for these docs — removing a resurrection but leaving a legitimately
    re-added doc (unmarked chunks) intact."""

    __tablename__ = "port_orphan_candidate"

    id: Mapped[int] = mapped_column(primary_key=True)

    # the port target: FUTURE for a reindex, the promoted live PRESENT for INSTANT
    search_settings_id: Mapped[int] = mapped_column(
        ForeignKey("search_settings.id", ondelete="CASCADE"),
        nullable=False,
    )

    # exactly one of cc_pair_id / port_user_id is set (see the CHECK below)
    cc_pair_id: Mapped[int | None] = mapped_column(
        ForeignKey("connector_credential_pair.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )
    port_user_id: Mapped[UUID | None] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("user.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )
    document_id: Mapped[str] = mapped_column(String, nullable=False)

    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    __table_args__ = (
        CheckConstraint(
            "num_nonnulls(cc_pair_id, port_user_id) = 1",
            name="ck_port_orphan_candidate_exactly_one_scope",
        ),
        # idempotent inserts + the sweep lookup, split per scope (NULLs are distinct
        # in Postgres, so a single all-column unique key can't dedup user rows).
        Index(
            "uq_port_orphan_candidate_connector",
            "search_settings_id",
            "cc_pair_id",
            "document_id",
            unique=True,
            postgresql_where=text("cc_pair_id IS NOT NULL"),
        ),
        Index(
            "uq_port_orphan_candidate_user",
            "search_settings_id",
            "port_user_id",
            "document_id",
            unique=True,
            postgresql_where=text("port_user_id IS NOT NULL"),
        ),
    )


class HierarchyFetchAttempt(Base):
    """Tracks attempts to fetch hierarchy nodes from a source"""

    __tablename__ = "hierarchy_fetch_attempt"

    id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), primary_key=True, default=uuid4
    )

    connector_credential_pair_id: Mapped[int] = mapped_column(
        ForeignKey("connector_credential_pair.id", ondelete="CASCADE"),
        nullable=False,
    )

    status: Mapped[IndexingStatus] = mapped_column(
        Enum(IndexingStatus, native_enum=False), nullable=False, index=True
    )

    # Statistics
    nodes_fetched: Mapped[int | None] = mapped_column(Integer, default=0)
    nodes_updated: Mapped[int | None] = mapped_column(Integer, default=0)

    # Error information (only filled if status = "failed")
    error_msg: Mapped[str | None] = mapped_column(Text, default=None)
    full_exception_trace: Mapped[str | None] = mapped_column(Text, default=None)

    # Timestamps
    time_created: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        index=True,
    )
    time_started: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )
    time_updated: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
    )

    # Relationships
    connector_credential_pair: Mapped["ConnectorCredentialPair"] = relationship(
        "ConnectorCredentialPair"
    )

    __table_args__ = (
        Index(
            "ix_hierarchy_fetch_attempt_cc_pair",
            connector_credential_pair_id,
        ),
    )


class IndexAttemptError(Base):
    __tablename__ = "index_attempt_errors"

    id: Mapped[int] = mapped_column(primary_key=True)

    index_attempt_id: Mapped[int] = mapped_column(
        ForeignKey("index_attempt.id"),
        nullable=False,
        index=True,
    )
    connector_credential_pair_id: Mapped[int] = mapped_column(
        ForeignKey("connector_credential_pair.id"),
        nullable=False,
        index=True,
    )

    document_id: Mapped[str | None] = mapped_column(String, nullable=True)
    document_link: Mapped[str | None] = mapped_column(String, nullable=True)

    entity_id: Mapped[str | None] = mapped_column(String, nullable=True)
    failed_time_range_start: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    failed_time_range_end: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    failure_message: Mapped[str] = mapped_column(Text)
    is_resolved: Mapped[bool] = mapped_column(Boolean, default=False)
    # Null while open and on rows older than the column.
    resolved_reason: Mapped[IndexAttemptErrorResolvedReason | None] = mapped_column(
        Enum(
            IndexAttemptErrorResolvedReason,
            native_enum=False,
            values_callable=lambda x: [e.value for e in x],
        ),
        nullable=True,
    )
    # The run that closed the error, null when an admin resolved it. SET NULL,
    # since the error belongs to its own attempt and outlives the closing one.
    resolved_by_index_attempt_id: Mapped[int | None] = mapped_column(
        ForeignKey("index_attempt.id", ondelete="SET NULL"),
        nullable=True,
    )
    resolved_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    error_type: Mapped[str | None] = mapped_column(String, nullable=True)
    # Users known to read the document when it failed, most likely first.
    # Null when none were known, and on rows older than the column.
    reader_hints: Mapped[list[str] | None] = mapped_column(
        postgresql.ARRAY(String), nullable=True
    )

    time_created: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
    )

    # This is the reverse side of the relationship
    index_attempt = relationship(
        "IndexAttempt",
        back_populates="error_rows",
        foreign_keys=[index_attempt_id],
    )

    __table_args__ = (
        # Each docprocessing batch resolves its documents' open errors.
        Index(
            "ix_index_attempt_errors_unresolved_cc_pair_document",
            "connector_credential_pair_id",
            "document_id",
            postgresql_where=text("NOT is_resolved"),
        ),
        # Backs the SET NULL when an attempt is deleted. Partial, since open and
        # admin-resolved rows hold null.
        Index(
            "ix_index_attempt_errors_resolved_by_index_attempt_id",
            "resolved_by_index_attempt_id",
            postgresql_where=text("resolved_by_index_attempt_id IS NOT NULL"),
        ),
    )


class CCPairRunResolution(Base):
    """A failed run, or a run with errors, an admin marked resolved. It keeps
    its status: the feed only moves it out of the open failures and errors."""

    __tablename__ = "cc_pair_run_resolution"

    # A CCPairRunKind value. A run id is unique only within its kind's table.
    run_kind: Mapped[str] = mapped_column(String, primary_key=True)
    attempt_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    cc_pair_id: Mapped[int] = mapped_column(
        ForeignKey("connector_credential_pair.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    resolved_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    # None when the system resolved it.
    resolved_by_user_id: Mapped[UUID | None] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("user.id", ondelete="SET NULL"),
        nullable=True,
    )


class IndexAttemptStageMetric(Base):
    """Per-stage timing aggregate for an `IndexAttempt`.

    One row per `(index_attempt_id, stage)` pair. The row holds running
    aggregates (count, sum, min, max, and Welford/Chan M2 accumulator) so we
    can derive average and standard deviation at read time without storing
    individual samples. See `plans/index-attempt-stage-metrics.md` for the
    write-path SQL and `onyx.db.index_attempt_metrics_models.STAGE_SCOPE`
    for the per-stage display scope.
    """

    __tablename__ = "index_attempt_stage_metric"

    id: Mapped[int] = mapped_column(primary_key=True)

    index_attempt_id: Mapped[int] = mapped_column(
        ForeignKey("index_attempt.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    stage: Mapped[IndexAttemptStage] = mapped_column(
        Enum(IndexAttemptStage, native_enum=False, length=40),
        nullable=False,
    )

    event_count: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    total_duration_ms: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0
    )
    # Welford / Chan running sum of squared deviations from the mean. Stored
    # as Float (DOUBLE PRECISION on PostgreSQL) so the SQL upsert can apply
    # Chan's parallel-combination formula without rounding drift.
    m2_duration_ms: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)

    min_duration_ms: Mapped[int | None] = mapped_column(
        BigInteger, nullable=True, default=None
    )
    max_duration_ms: Mapped[int | None] = mapped_column(
        BigInteger, nullable=True, default=None
    )

    time_first_event: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, default=None
    )
    time_last_event: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, default=None
    )

    index_attempt: Mapped["IndexAttempt"] = relationship(
        "IndexAttempt", back_populates="stage_metrics"
    )

    __table_args__ = (
        UniqueConstraint(
            "index_attempt_id",
            "stage",
            name="uq_index_attempt_stage_metric_attempt_stage",
        ),
    )


class SyncRecord(Base):
    """
    Represents the status of a "sync" operation (e.g. document set, user group, deletion).

    A "sync" operation is an operation which needs to update a set of documents within
    Vespa, usually to match the state of Postgres.
    """

    __tablename__ = "sync_record"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    # document set id, user group id, or deletion id
    entity_id: Mapped[int] = mapped_column(Integer)

    sync_type: Mapped[SyncType] = mapped_column(Enum(SyncType, native_enum=False))
    sync_status: Mapped[SyncStatus] = mapped_column(Enum(SyncStatus, native_enum=False))

    num_docs_synced: Mapped[int] = mapped_column(Integer, default=0)
    num_docs_failed: Mapped[int] = mapped_column(Integer, default=0, server_default="0")

    sync_start_time: Mapped[datetime.datetime] = mapped_column(DateTime(timezone=True))
    sync_end_time: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # Why the sync failed, for the pair's run history. Only prunes write it.
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)

    __table_args__ = (
        Index(
            "ix_sync_record_entity_id_sync_type_sync_start_time",
            "entity_id",
            "sync_type",
            "sync_start_time",
        ),
        Index(
            "ix_sync_record_entity_id_sync_type_sync_status",
            "entity_id",
            "sync_type",
            "sync_status",
        ),
    )


class HierarchyNodeByConnectorCredentialPair(Base):
    """Tracks which cc_pairs reference each hierarchy node.

    During pruning, stale entries are removed for the current cc_pair.
    Hierarchy nodes with zero remaining entries are then deleted.
    """

    __tablename__ = "hierarchy_node_by_connector_credential_pair"

    hierarchy_node_id: Mapped[int] = mapped_column(
        ForeignKey("hierarchy_node.id", ondelete="CASCADE"), primary_key=True
    )
    connector_id: Mapped[int] = mapped_column(primary_key=True)
    credential_id: Mapped[int] = mapped_column(primary_key=True)

    __table_args__ = (
        ForeignKeyConstraint(
            ["connector_id", "credential_id"],
            [
                "connector_credential_pair.connector_id",
                "connector_credential_pair.credential_id",
            ],
            ondelete="CASCADE",
            onupdate="CASCADE",
        ),
        Index(
            "ix_hierarchy_node_cc_pair_connector_credential",
            "connector_id",
            "credential_id",
        ),
    )


class DocumentByConnectorCredentialPair(Base):
    """Represents an indexing of a document by a specific connector / credential pair"""

    __tablename__ = "document_by_connector_credential_pair"

    id: Mapped[str] = mapped_column(ForeignKey("document.id"), primary_key=True)
    # TODO: transition this to use the ConnectorCredentialPair id directly
    connector_id: Mapped[int] = mapped_column(
        ForeignKey("connector.id", ondelete="CASCADE"), primary_key=True
    )
    credential_id: Mapped[int] = mapped_column(
        ForeignKey("credential.id", ondelete="CASCADE"), primary_key=True
    )

    # used to better keep track of document counts at a connector level
    # e.g. if a document is added as part of permission syncing, it should
    # not be counted as part of the connector's document count until
    # the actual indexing is complete
    has_been_indexed: Mapped[bool] = mapped_column(Boolean)

    connector: Mapped[Connector] = relationship(
        "Connector", back_populates="documents_by_connector", passive_deletes=True
    )
    credential: Mapped[Credential] = relationship(
        "Credential", back_populates="documents_by_credential", passive_deletes=True
    )

    __table_args__ = (
        Index(
            "idx_document_cc_pair_connector_credential",
            "connector_id",
            "credential_id",
            unique=False,
        ),
        # Index to optimize get_document_counts_for_cc_pairs query pattern
        Index(
            "idx_document_cc_pair_counts",
            "connector_id",
            "credential_id",
            "has_been_indexed",
            unique=False,
        ),
    )


"""
Messages Tables
"""


class ChatSession(Base):
    __tablename__ = "chat_session"
    __table_args__ = (
        # Backs the chat-history sidebar query: filter on (user_id,
        # onyxbot_flow), order by time_updated DESC.
        Index(
            "ix_chat_session_user_id_onyxbot_flow_time_updated",
            "user_id",
            "onyxbot_flow",
            desc("time_updated"),
        ),
    )

    id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), primary_key=True, default=uuid4
    )
    # The immediate parent's response that created this child session.
    spawned_by_message_id: Mapped[int | None] = mapped_column(
        ForeignKey("chat_message.id", ondelete="CASCADE"), nullable=True, index=True
    )
    agent_name: Mapped[str | None] = mapped_column(String, nullable=True)
    # The name of the agent definition that a subagent was started with.
    agent_type: Mapped[str | None] = mapped_column(String, nullable=True)
    restoration_config: Mapped[ResearchConfiguration | ChatConfiguration | None] = (
        mapped_column(
            PydanticType(
                ResearchConfiguration | ChatConfiguration, sanitize_strings=True
            ),
            nullable=True,
        )
    )
    user_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("user.id", ondelete="CASCADE"), nullable=True
    )
    persona_id: Mapped[int | None] = mapped_column(
        ForeignKey("persona.id"), nullable=True
    )
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    # This chat created by OnyxBot
    onyxbot_flow: Mapped[bool] = mapped_column(Boolean, default=False)
    # Pinned at creation, so a later setting change cannot alter a live
    # session. NULL is an ordinary chat and records normally. Of the incognito
    # modes only FULL_HISTORY writes conversation content into messages.
    incognito_record_mode: Mapped[IncognitoRecordMode | None] = mapped_column(
        Enum(
            IncognitoRecordMode,
            native_enum=False,
            values_callable=lambda x: [e.value for e in x],
        ),
        nullable=True,
        default=None,
    )
    # Only ever set to True if system is set to not hard-delete chats
    deleted: Mapped[bool] = mapped_column(Boolean, default=False)
    # controls whether or not this conversation is viewable by others
    shared_status: Mapped[ChatSessionSharedStatus] = mapped_column(
        Enum(ChatSessionSharedStatus, native_enum=False),
        default=ChatSessionSharedStatus.PRIVATE,
    )

    current_alternate_model: Mapped[str | None] = mapped_column(String, default=None)

    # The chat's "Your Chrome" switch: True drives the owner's Chrome, False
    # the sandbox's browser. None until the chat's first turn, which takes the
    # owner's default browser.
    use_chrome: Mapped[bool | None] = mapped_column(Boolean, nullable=True)

    slack_thread_id: Mapped[str | None] = mapped_column(
        String, nullable=True, default=None
    )

    project_id: Mapped[int | None] = mapped_column(
        ForeignKey("user_project.id"), nullable=True
    )

    project: Mapped["UserProject"] = relationship(
        "UserProject", back_populates="chat_sessions", foreign_keys=[project_id]
    )

    # the latest "overrides" specified by the user. These take precedence over
    # the attached persona. However, overrides specified directly in the
    # `send-message` call will take precedence over these.
    # NOTE: currently only used by the chat seeding flow, will be used in the
    # future once we allow users to override default values via the Chat UI
    # itself
    llm_override: Mapped[LLMOverride | None] = mapped_column(
        PydanticType(LLMOverride), nullable=True
    )

    # The latest temperature override specified by the user
    temperature_override: Mapped[float | None] = mapped_column(Float, nullable=True)
    # User-pinned reasoning level. NULL means no override, AUTO is never stored.
    reasoning_effort_override: Mapped[ReasoningEffort | None] = mapped_column(
        Enum(
            ReasoningEffort,
            native_enum=False,
            values_callable=lambda x: [e.value for e in x],
        ),
        nullable=True,
    )

    prompt_override: Mapped[PromptOverride | None] = mapped_column(
        PydanticType(PromptOverride), nullable=True
    )
    # The tools, plugins and search filters the user last picked. Turns the
    # server starts use them; NULL means the agent's tools.
    tool_options: Mapped[ToolOptions | None] = mapped_column(
        PydanticType(ToolOptions), nullable=True
    )
    # The last request header values that the agent's tool argument
    # overrides read, by lowercase name. Turns the server starts use them.
    tool_argument_headers: Mapped[dict[str, str] | None] = mapped_column(
        postgresql.JSONB(), nullable=True
    )
    # When the user stopped the chat; queued turns wait until the next turn starts.
    queue_paused_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # When the owner pinned the chat to their sidebar. NULL is not pinned.
    pinned_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # The chat's last activity: a new user message sets it
    # (`update_chat_session_updated_at_timestamp`). No onupdate: a rename or
    # another write to the row does not make the chat more recent.
    time_updated: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
    )
    time_created: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    user: Mapped[User] = relationship("User", back_populates="chat_sessions")
    messages: Mapped[list["ChatMessage"]] = relationship(
        "ChatMessage",
        back_populates="chat_session",
        cascade="all, delete-orphan",
        foreign_keys="ChatMessage.chat_session_id",
    )
    persona: Mapped["Persona"] = relationship("Persona")


class ChatResponseCheckpoint(Base):
    """Saved execution state for resuming an intentionally paused response."""

    __tablename__ = "chat_response_checkpoint"

    chat_message_id: Mapped[int] = mapped_column(
        ForeignKey("chat_message.id", ondelete="CASCADE"), primary_key=True
    )
    # Ownership version; separate from the runtime revision stored in state.
    ownership_version: Mapped[int] = mapped_column(
        BigInteger, default=0, server_default="0"
    )
    state: Mapped[dict[str, JsonValue]] = mapped_column(PGJSONB)
    # The foreground child runs that the parked run waits for, by response ID,
    # so finding resumable runs reads no state.
    child_run_ids: Mapped[list[int]] = mapped_column(
        postgresql.ARRAY(Integer), nullable=False, default=list, server_default="{}"
    )
    # The file IDs of the parked programs' dumps that this checkpoint saved.
    # They are deleted when the checkpoint ends or a new one replaces it.
    dump_file_ids: Mapped[list[str]] = mapped_column(
        postgresql.ARRAY(String), nullable=False, default=list, server_default="{}"
    )


class ApprovalRequest(Base):
    """An action in a chat that waits for the user's decision.

    The ID is the waiter's request ID, such as a run's input request ID.
    ``decision IS NULL`` is pending. A ``SESSION_GRANT`` approval also approves
    later requests of the same action in the chat session.
    """

    __tablename__ = "approval_request"
    __table_args__ = (
        Index(
            "ix_approval_request_session_action",
            "chat_session_id",
            "integration_action_id",
        ),
        Index("ix_approval_request_chat_message", "chat_message_id"),
    )

    id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), primary_key=True, default=uuid4
    )
    chat_session_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("chat_session.id", ondelete="CASCADE"),
        nullable=False,
    )
    # The response that waits for the decision.
    chat_message_id: Mapped[int] = mapped_column(
        ForeignKey("chat_message.id", ondelete="CASCADE"), nullable=False
    )
    # The old key, for a rollback. New rows leave it NULL.
    gated_app_id: Mapped[int | None] = mapped_column(
        ForeignKey("gated_app.id", ondelete="CASCADE"), nullable=True
    )
    # The integration of the action. Keys session grants and the policy
    # re-check. NULL for a built-in Onyx action, and after the integration is
    # deleted.
    integration_id: Mapped[int | None] = mapped_column(
        Integer,
        ForeignKey(
            "integration.id",
            ondelete="SET NULL",
            name="fk_approval_request_integration_id",
        ),
        nullable=True,
    )
    # The integration action that the request asks to run. NULL for a
    # built-in Onyx action, and after the action is deleted.
    integration_action_id: Mapped[int | None] = mapped_column(
        Integer,
        ForeignKey(
            "integration_action.id",
            ondelete="SET NULL",
            name="fk_approval_request_integration_action_id",
        ),
        nullable=True,
    )
    # The key of a built-in Onyx action, `onyx:<operation>`. NULL for an
    # integration action.
    builtin_action: Mapped[str | None] = mapped_column(String, nullable=True)
    # The call of the response's step whose card shows the request: the call
    # that waits, or the call whose tool, such as a program, made it. Places
    # the request's record when the saved response is shown again.
    tool_call_id: Mapped[str] = mapped_column(String, nullable=False)
    # The name and display name of the tool of the call that waits, for the
    # request's record and the result the model sees.
    tool_name: Mapped[str] = mapped_column(String, nullable=False)
    display_name: Mapped[str] = mapped_column(String, nullable=False)
    # What the card shows of the call that waits: its arguments, or what its
    # tool's approval_details gives.
    arguments: Mapped[dict[str, JsonValue]] = mapped_column(PGJSONB, nullable=False)
    # Why a plugin hook asked for the request, for its card. None when no
    # hook asked.
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    decision: Mapped[ApprovalDecision | None] = mapped_column(
        Enum(ApprovalDecision, native_enum=False, name="approvaldecision"),
        nullable=True,
    )
    decided_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    decided_via: Mapped[ApprovalDecidedVia | None] = mapped_column(
        Enum(ApprovalDecidedVia, native_enum=False, name="approvaldecidedvia"),
        nullable=True,
    )
    # The Auto Approve Model's reason for an AUTO_MODEL decision.
    decision_reason: Mapped[str | None] = mapped_column(String, nullable=True)


class QuestionRequest(Base):
    """Questions that a response's agent asked the user, and their answers.

    The ID is the run's input request ID. ``outcome IS NULL`` waits. An
    ANSWERED request has ``answers`` from its card, or the ``message`` that
    the user typed in the chat instead.
    """

    __tablename__ = "question_request"
    __table_args__ = (
        Index("ix_question_request_chat_message", "chat_message_id"),
        Index("ix_question_request_chat_session", "chat_session_id"),
    )

    id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True)
    chat_session_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("chat_session.id", ondelete="CASCADE"),
        nullable=False,
    )
    # The response that waits for the answers.
    chat_message_id: Mapped[int] = mapped_column(
        ForeignKey("chat_message.id", ondelete="CASCADE"), nullable=False
    )
    # The call of the response's step that asked; places the request's record
    # when the saved response is shown again.
    tool_call_id: Mapped[str] = mapped_column(String, nullable=False)
    # The call's questions (`ToolQuestion`), as the card shows them.
    questions: Mapped[list[dict[str, JsonValue]]] = mapped_column(
        PGJSONB, nullable=False
    )
    # The card's answers (`ToolQuestionAnswer`), in question order.
    answers: Mapped[list[dict[str, JsonValue]] | None] = mapped_column(
        PGJSONB, nullable=True
    )
    # The MCP server's form that the questions show (`SavedElicitation`);
    # None for the other questions.
    elicitation: Mapped[dict[str, JsonValue] | None] = mapped_column(
        PGJSONB, nullable=True
    )
    message: Mapped[str | None] = mapped_column(Text, nullable=True)
    outcome: Mapped[QuestionOutcome | None] = mapped_column(
        Enum(QuestionOutcome, native_enum=False, name="questionoutcome"),
        nullable=True,
    )
    answered_via: Mapped[QuestionAnsweredVia | None] = mapped_column(
        Enum(QuestionAnsweredVia, native_enum=False, name="questionansweredvia"),
        nullable=True,
    )
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    resolved_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class ChatMessage(Base):
    """Questions, complete responses, and context summaries in a conversation tree."""

    __tablename__ = "chat_message"
    __table_args__ = (
        # Backs every session-scoped message lookup (history replay, the
        # failed-session check, retention/GC deletes and the cascade delete of
        # a session's messages), which otherwise seq-scan chat_message.
        Index("ix_chat_message_chat_session_id", "chat_session_id"),
    )

    # Optional: the column stays SERIAL, so inserts keep the server default.
    # reserve_stream_id takes IDs from this Sequence in the tenant schema.
    id: Mapped[int] = mapped_column(
        Sequence("chat_message_id_seq", optional=True), primary_key=True
    )

    response_status: Mapped[RunStatus | None] = mapped_column(
        Enum(
            RunStatus,
            native_enum=False,
            values_callable=lambda values: [v.value for v in values],
        ),
        nullable=True,
    )
    response_failure: Mapped[RunFailure | None] = mapped_column(
        PydanticType(RunFailure, sanitize_strings=True), nullable=True
    )
    invoking_tool_call_id: Mapped[int | None] = mapped_column(
        Integer, nullable=True, index=True
    )
    invoking_tool_call: Mapped["ToolCall | None"] = relationship(
        "ToolCall",
        primaryjoin="foreign(ChatMessage.invoking_tool_call_id) == ToolCall.id",
    )
    response_items: Mapped[list["ChatResponseItem"]] = relationship(
        "ChatResponseItem",
        back_populates="response",
        order_by="ChatResponseItem.step_index",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )

    # Where is this message located
    chat_session_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("chat_session.id", ondelete="CASCADE")
    )

    # Parent message pointer for the tree structure, nullable because the first message is
    # an empty root node to allow edits on the first message of a session.
    parent_message_id: Mapped[int | None] = mapped_column(
        ForeignKey("chat_message.id"), nullable=True, index=True
    )
    # This only maps to the latest because only that message chain is needed.
    # It can be updated as needed to trace other branches.
    latest_child_message_id: Mapped[int | None] = mapped_column(
        ForeignKey("chat_message.id"), nullable=True
    )

    # Set on summary messages: the ID of the last covered message. `chat:<id>`
    # covers the whole chat message with that row ID.
    last_summarized_message_id: Mapped[str | None] = mapped_column(
        String, nullable=True
    )

    # For multi-model turns: the user message points to which assistant response
    # was selected as the preferred one to continue the conversation with.
    preferred_response_id: Mapped[int | None] = mapped_column(
        ForeignKey("chat_message.id", ondelete="SET NULL"), nullable=True
    )

    # The display name of the model that generated this assistant message
    model_display_name: Mapped[str | None] = mapped_column(String, nullable=True)

    # Requested reasoning effort plus the kwargs actually sent to the provider.
    request_params: Mapped[dict[str, JsonValue] | None] = mapped_column(
        postgresql.JSONB(), nullable=True
    )

    # Legacy display text; SDK readers use the thinking in response items.
    reasoning_tokens: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Current clients and search read the formatted final answer.
    message: Mapped[str] = mapped_column(Text)
    token_count: Mapped[int] = mapped_column(Integer)
    message_type: Mapped[MessageType] = mapped_column(
        Enum(MessageType, native_enum=False)
    )
    # Files attached to the message, when parsed into history, it becomes a separate message
    files: Mapped[list[FileDescriptor] | None] = mapped_column(
        postgresql.JSONB(), nullable=True
    )
    # What the user tagged in the question, as the turn accepted it. A skill
    # keeps the version the user ran.
    mentions: Mapped[list[RecordedMention]] = mapped_column(
        PydanticListType(RecordedMention),
        default=list,
        server_default=text("'[]'::jsonb"),
    )
    # The `<skill>` message of each picked skill, which follows the question
    # in history; empty in a row that keeps no conversation content. Only
    # the history the model gets loads it.
    skill_messages: Mapped[list[PickedSkillMessage]] = mapped_column(
        PydanticListType(PickedSkillMessage),
        default=list,
        server_default=text("'[]'::jsonb"),
        deferred=True,
    )

    # Maps the citation numbers to a SearchDoc id
    citations: Mapped[dict[int, int] | None] = mapped_column(
        postgresql.JSONB(), nullable=True
    )

    # Metadata
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    time_sent: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    # True if this assistant message is a clarification question (deep research flow)
    is_clarification: Mapped[bool] = mapped_column(Boolean, default=False)
    # True if this assistant message answers a deep research turn. Set when the
    # answer is reserved, so each run (regenerations too) has one. A run that
    # only asked a clarifying question also has is_clarification set.
    is_deep_research: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    # True if this assistant message is one answer of a multi-model turn. Set
    # when the answers are reserved; a regeneration is never one.
    is_multi_model_response: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    # Duration in seconds for processing this message (assistant messages only)
    processing_duration_seconds: Mapped[float | None] = mapped_column(
        Float, nullable=True
    )

    # Relationships
    chat_session: Mapped[ChatSession] = relationship(
        "ChatSession",
        back_populates="messages",
        foreign_keys=[chat_session_id],
    )

    chat_message_feedbacks: Mapped[list["ChatMessageFeedback"]] = relationship(
        "ChatMessageFeedback",
        back_populates="chat_message",
    )

    document_feedbacks: Mapped[list["DocumentRetrievalFeedback"]] = relationship(
        "DocumentRetrievalFeedback",
        back_populates="chat_message",
    )

    # Even though search docs come from tool calls, the answer has a final set of saved search docs that we will show
    search_docs: Mapped[list["SearchDoc"]] = relationship(
        "SearchDoc",
        secondary=ChatMessage__SearchDoc.__table__,
        back_populates="chat_messages",
        cascade="all, delete-orphan",
        single_parent=True,
    )

    parent_message: Mapped["ChatMessage | None"] = relationship(
        "ChatMessage",
        foreign_keys=[parent_message_id],
        remote_side="ChatMessage.id",
    )

    latest_child_message: Mapped["ChatMessage | None"] = relationship(
        "ChatMessage",
        foreign_keys=[latest_child_message_id],
        remote_side="ChatMessage.id",
    )

    preferred_response: Mapped["ChatMessage | None"] = relationship(
        "ChatMessage",
        foreign_keys=[preferred_response_id],
        remote_side="ChatMessage.id",
    )

    # Chat messages only need to know their immediate tool call children
    # If there are nested tool calls, they are stored in the tool_call_children relationship.
    tool_calls: Mapped[list["ToolCall"] | None] = relationship(
        "ToolCall",
        back_populates="chat_message",
        foreign_keys="ToolCall.parent_chat_message_id",
    )

    standard_answers: Mapped[list["StandardAnswer"]] = relationship(
        "StandardAnswer",
        secondary=ChatMessage__StandardAnswer.__table__,
        back_populates="chat_messages",
    )


class AcceptedChatInputRecord(BaseModel):
    """A message a model generation accepted, with its provenance and the
    records of what a user message picked."""

    id: str
    source: InputSource
    source_run_id: str | None = None
    content: str
    mentions: list[RecordedMention] = Field(default_factory=list)


class AcceptedChatInput(AcceptedChatInputRecord):
    """An accepted message as stored, with the `<skill>` message of each pick."""

    skill_messages: list[PickedSkillMessage] = Field(default_factory=list)


class ChatResponseItem(Base):
    """One recorded model generation and its display settings."""

    __tablename__ = "chat_response_item"
    __table_args__ = (
        CheckConstraint("step_index >= 0", name="ck_response_item_step_index"),
        Index(
            "uq_response_item_step",
            "chat_message_id",
            "step_index",
            unique=True,
        ),
        Index(
            "uq_response_item_answer",
            "chat_message_id",
            unique=True,
            postgresql_where=text("is_answer"),
        ),
    )
    id: Mapped[str] = mapped_column(String, primary_key=True)
    chat_message_id: Mapped[int] = mapped_column(
        ForeignKey("chat_message.id", ondelete="CASCADE")
    )
    step_index: Mapped[int] = mapped_column(Integer)
    message: Mapped[AssistantMessage] = mapped_column(
        PydanticType(AssistantMessage, sanitize_strings=True, none_as_null=True),
    )
    # Messages this generation accepted before it started, in model order.
    # An input accepted between steps is stored only here, on the step that read
    # it; it is not a chat_message row. See chat-persistence.md for the routing.
    inputs: Mapped[list[AcceptedChatInput]] = mapped_column(
        PydanticListType(AcceptedChatInput),
        default=list,
        server_default=text("'[]'::jsonb"),
    )
    generation_status: Mapped[ExecutionStatus] = mapped_column(
        Enum(
            ExecutionStatus,
            native_enum=False,
            values_callable=lambda values: [v.value for v in values],
        ),
    )
    is_answer: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="false"
    )
    rendering: Mapped[dict[str, JsonValue] | None] = mapped_column(
        postgresql.JSONB(), nullable=True
    )
    response: Mapped["ChatMessage"] = relationship(
        "ChatMessage",
        back_populates="response_items",
        foreign_keys=[chat_message_id],
    )


class ChatInput(Base):
    """A pending message for a chat or agent session; consuming it deletes the row.

    A message is in exactly one place at any moment. A step that reads a
    `send` moves it to `ChatResponseItem.inputs`; a turn that accepts any other
    message moves it to a USER `ChatMessage`. The routing table is in
    `.agents/feature-map/components/chat-persistence.md`.

    `agent_result` rows exist from the child response's reservation and become
    readable when it finishes. Rows from child agents name the root response of
    the invocation, which decides branch visibility.
    """

    __tablename__ = "chat_input"
    __table_args__ = (
        # IS TRUE: a NULL comparison makes CHECK pass, so require a true result.
        CheckConstraint(
            "((source = 'human' AND delivery IN ('send', 'queue', 'interrupt') "
            "AND invoking_tool_call_id IS NULL AND max_steps IS NULL "
            "AND root_response_id IS NULL) OR "
            "(source = 'agent' AND delivery IN ('send', 'queue') "
            "AND invoking_tool_call_id IS NOT NULL AND max_steps > 0 "
            "AND root_response_id IS NOT NULL) OR "
            "(source = 'agent_result' AND delivery IS NULL "
            "AND source_response_id IS NOT NULL AND root_response_id IS NOT NULL)) "
            "IS TRUE",
            name="ck_chat_input_source",
        ),
        Index("ix_chat_input_recipient", "recipient_session_id", "id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    recipient_session_id: Mapped[UUID] = mapped_column(
        ForeignKey("chat_session.id", ondelete="CASCADE")
    )
    message_id: Mapped[str] = mapped_column(String)
    source: Mapped[InputSource] = mapped_column(
        Enum(
            InputSource,
            native_enum=False,
            values_callable=lambda values: [v.value for v in values],
        )
    )
    invoking_tool_call_id: Mapped[int | None] = mapped_column(
        ForeignKey("tool_call.id", ondelete="CASCADE"), nullable=True, index=True
    )
    source_response_id: Mapped[int | None] = mapped_column(
        ForeignKey("chat_message.id", ondelete="CASCADE"), nullable=True, index=True
    )
    target_response_id: Mapped[int | None] = mapped_column(
        ForeignKey("chat_message.id", ondelete="CASCADE"), nullable=True, index=True
    )
    root_response_id: Mapped[int | None] = mapped_column(
        ForeignKey("chat_message.id", ondelete="CASCADE"), nullable=True, index=True
    )
    delivery: Mapped[MessageDelivery | None] = mapped_column(
        Enum(
            MessageDelivery,
            native_enum=False,
            values_callable=lambda values: [v.value for v in values],
        ),
        nullable=True,
    )
    content: Mapped[str] = mapped_column(Text)
    # A queued or interrupting human message starts its turn as Deep Research.
    deep_research: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="false"
    )
    # The model the composer showed when a queued or interrupting message was sent.
    llm_override: Mapped[LLMOverride | None] = mapped_column(
        PydanticType(LLMOverride), nullable=True
    )
    # What the user tagged in a queued or interrupting message; its turn
    # resolves the mentions when it accepts the message.
    mentions: Mapped[list[Mention]] = mapped_column(
        PydanticListType(Mention), default=list, server_default=text("'[]'::jsonb")
    )
    # The request header values that the agent's tool argument overrides
    # read, from the request that queued the message; its turn uses them.
    argument_headers: Mapped[dict[str, str] | None] = mapped_column(
        postgresql.JSONB(), nullable=True
    )
    max_steps: Mapped[int | None] = mapped_column(Integer, nullable=True)
    total_timeout_s: Mapped[float | None] = mapped_column(Float, nullable=True)
    invoking_tool_call: Mapped["ToolCall | None"] = relationship(
        "ToolCall", foreign_keys=[invoking_tool_call_id]
    )


# Tool result details that saved responses, checkpoints and temporary chats keep,
# told apart by their `type` literal.
SavedToolResultDetails = Annotated[
    SearchDocsResponse
    | ResearchAgentCallResult
    | CustomToolCallSummary
    | FileReadResult
    | LlmPythonExecutionResult
    | MemoryResult
    | LegacyMemoryResult
    | ToolExecutionError
    | FinalImageGenerationResponse
    | CodeModeExecutionResult
    | AgentWaitDetails
    | SandboxExecResult
    | ApplyPatchResult
    | PublishedFiles
    | QuestionToolDetails
    | MentionAnswerDetails,
    Field(discriminator="type"),
]
SAVED_TOOL_RESULT_TYPES: tuple[type[BaseModel], ...] = get_args(
    get_args(SavedToolResultDetails)[0]
)


class StoredToolResult(ToolResultMessage):
    """Tool output with durable application details that can be restored from JSON."""

    details: SavedToolResultDetails | None = None


_SAVED_TOOL_DETAIL_TAGS = frozenset(
    kind.model_fields["type"].default for kind in SAVED_TOOL_RESULT_TYPES
)


class UnavailableStoredToolResult(StoredToolResult):
    """A completed result whose display schema is unavailable."""


def _read_stored_tool_result(value: object) -> object:
    if isinstance(value, dict):
        details = value.get("details")
        if (
            isinstance(details, dict)
            and isinstance(tag := details.get("type"), str)
            and tag not in _SAVED_TOOL_DETAIL_TAGS
        ):
            result = UnavailableStoredToolResult.model_validate(
                {**value, "details": None}
            )
            result.content = ""
            return result
    return value


class ToolCall(Base):
    """Invocation arguments and their recorded output, with related search documents."""

    __tablename__ = "tool_call"

    id: Mapped[int] = mapped_column(primary_key=True)

    operation_status: Mapped[ExecutionStatus | None] = mapped_column(
        Enum(
            ExecutionStatus,
            native_enum=False,
            values_callable=lambda values: [v.value for v in values],
        ),
        nullable=True,
    )
    result: Mapped[StoredToolResult | None] = mapped_column(
        PydanticType(
            Annotated[StoredToolResult, BeforeValidator(_read_stored_tool_result)],
            sanitize_strings=True,
        ),
        nullable=True,
    )
    chat_session_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("chat_session.id", ondelete="CASCADE")
    )

    # If this is not None, it's a top level tool call from the user message
    # If this is None, it's a lower level call from another tool/agent
    parent_chat_message_id: Mapped[int | None] = mapped_column(
        ForeignKey("chat_message.id", ondelete="CASCADE"), nullable=True, index=True
    )
    # If this is not None, this tool call is a child of another tool call
    parent_tool_call_id: Mapped[int | None] = mapped_column(
        ForeignKey("tool_call.id", ondelete="CASCADE"), nullable=True
    )
    # The tools with the same turn number (and parent) were called in parallel
    # Ones with different turn numbers (and same parent) were called sequentially
    turn_number: Mapped[int] = mapped_column(Integer)
    # Index order of tool calls from the LLM for parallel tool calls
    tab_index: Mapped[int] = mapped_column(Integer, default=0)

    # Not a FK because we want to be able to delete the tool without deleting
    # this entry
    tool_id: Mapped[int | None] = mapped_column(Integer(), nullable=True)
    # The tool's display name when called; None for a tool without one.
    display_name: Mapped[str | None] = mapped_column(String(), nullable=True)
    # This is needed because LLMs expect the tool call and the response to have matching IDs
    # This is better than just regenerating one randomly
    tool_call_id: Mapped[str] = mapped_column(String())
    # Legacy pre-tool display text; SDK readers use the assistant model message.
    reasoning_tokens: Mapped[str | None] = mapped_column(Text, nullable=True)
    # For "Agents" like the Research Agent for Deep Research -
    # the argument and final report are stored as the argument and response.
    tool_call_arguments: Mapped[dict[str, JsonValue]] = mapped_column(
        postgresql.JSONB()
    )
    # The arguments that the tool ran with, when a plugin hook changed the
    # model's; None otherwise. Only the user sees them: the model's history
    # keeps `tool_call_arguments`.
    executed_arguments: Mapped[dict[str, JsonValue] | None] = mapped_column(
        postgresql.JSONB(), nullable=True
    )
    legacy_response: Mapped[str] = mapped_column("tool_call_response", Text, default="")

    @property
    def tool_call_response(self) -> str:
        return self.result.text if self.result is not None else self.legacy_response

    @tool_call_response.setter
    def tool_call_response(self, value: str) -> None:
        self.legacy_response = value

    # This just counts the number of tokens in the arg because it's all that's kept for the history
    # Only the top level tools (the ones with a parent_chat_message_id) have token counts that are counted
    # towards the session total.
    tool_call_tokens: Mapped[int] = mapped_column(Integer())
    # For image generation tool - stores GeneratedImage objects for replay
    generated_images: Mapped[list[dict] | None] = mapped_column(
        postgresql.JSONB(), nullable=True
    )

    # Relationships
    chat_session: Mapped[ChatSession] = relationship(
        "ChatSession", foreign_keys=[chat_session_id]
    )

    chat_message: Mapped["ChatMessage | None"] = relationship(
        "ChatMessage",
        foreign_keys=[parent_chat_message_id],
        back_populates="tool_calls",
    )
    parent_tool_call: Mapped["ToolCall | None"] = relationship(
        "ToolCall",
        foreign_keys=[parent_tool_call_id],
        remote_side="ToolCall.id",
    )
    tool_call_children: Mapped[list["ToolCall"]] = relationship(
        "ToolCall",
        foreign_keys=[parent_tool_call_id],
        back_populates="parent_tool_call",
    )
    # Other tools may need to save other things, might need to figure out a more generic way to store
    # rich tool returns
    search_docs: Mapped[list["SearchDoc"]] = relationship(
        "SearchDoc",
        secondary=ToolCall__SearchDoc.__table__,
        back_populates="tool_calls",
        cascade="all, delete-orphan",
        single_parent=True,
        # The order the tool returned them in, which a fetch call's replay
        # shows. Rows saved before `position` existed fall back to id order.
        order_by=lambda: [ToolCall__SearchDoc.position, SearchDoc.id],
    )


class SearchDoc(Base):
    """Different from Document table. This one stores the state of a document from a retrieval.
    This allows chat sessions to be replayed with the searched docs

    Notably, this does not include the contents of the Document/Chunk, during inference if a stored
    SearchDoc is selected, an inference must be remade to retrieve the contents
    """

    __tablename__ = "search_doc"

    id: Mapped[int] = mapped_column(primary_key=True)
    document_id: Mapped[str] = mapped_column(String)
    chunk_ind: Mapped[int] = mapped_column(Integer)
    semantic_id: Mapped[str] = mapped_column(String)
    link: Mapped[str | None] = mapped_column(String, nullable=True)
    blurb: Mapped[str] = mapped_column(String)
    boost: Mapped[int] = mapped_column(Integer)
    source_type: Mapped[DocumentSource] = mapped_column(
        Enum(DocumentSource, native_enum=False)
    )
    hidden: Mapped[bool] = mapped_column(Boolean)
    doc_metadata: Mapped[dict[str, str | list[str]]] = mapped_column(postgresql.JSONB())
    score: Mapped[float] = mapped_column(Float)
    match_highlights: Mapped[list[str]] = mapped_column(postgresql.ARRAY(String))
    # This is for the document, not this row in the table
    updated_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    primary_owners: Mapped[list[str] | None] = mapped_column(
        postgresql.ARRAY(String), nullable=True
    )
    secondary_owners: Mapped[list[str] | None] = mapped_column(
        postgresql.ARRAY(String), nullable=True
    )
    is_internet: Mapped[bool] = mapped_column(Boolean, default=False, nullable=True)
    # The document's `Document.file_id` when it was cited
    file_id: Mapped[str | None] = mapped_column(String, nullable=True)

    is_relevant: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    relevance_explanation: Mapped[str | None] = mapped_column(String, nullable=True)

    chat_messages: Mapped[list["ChatMessage"]] = relationship(
        "ChatMessage",
        secondary=ChatMessage__SearchDoc.__table__,
        back_populates="search_docs",
    )

    tool_calls: Mapped[list["ToolCall"]] = relationship(
        "ToolCall",
        secondary=ToolCall__SearchDoc.__table__,
        back_populates="search_docs",
    )


class SearchQuery(Base):
    # This table contains search queries for the Search UI. There are no followups and less is stored because the reply
    # functionality is simply to rerun the search query again as things may have changed and this is more common for search.
    __tablename__ = "search_query"
    id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), primary_key=True, default=uuid4
    )
    user_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("user.id", ondelete="CASCADE")
    )
    query: Mapped[str] = mapped_column(String)
    query_expansions: Mapped[list[str] | None] = mapped_column(
        postgresql.ARRAY(String), nullable=True
    )
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


"""
Feedback, Logging, Metrics Tables
"""


class DocumentRetrievalFeedback(Base):
    __tablename__ = "document_retrieval_feedback"

    id: Mapped[int] = mapped_column(primary_key=True)
    chat_message_id: Mapped[int | None] = mapped_column(
        ForeignKey("chat_message.id", ondelete="SET NULL"), nullable=True
    )
    document_id: Mapped[str] = mapped_column(ForeignKey("document.id"))
    # How high up this document is in the results, 1 for first
    document_rank: Mapped[int] = mapped_column(Integer)
    clicked: Mapped[bool] = mapped_column(Boolean, default=False)
    feedback: Mapped[SearchFeedbackType | None] = mapped_column(
        Enum(SearchFeedbackType, native_enum=False), nullable=True
    )

    chat_message: Mapped[ChatMessage] = relationship(
        "ChatMessage",
        back_populates="document_feedbacks",
        foreign_keys=[chat_message_id],
    )
    document: Mapped[Document] = relationship(
        "Document", back_populates="retrieval_feedbacks"
    )


class ChatMessageFeedback(Base):
    __tablename__ = "chat_feedback"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    chat_message_id: Mapped[int | None] = mapped_column(
        ForeignKey("chat_message.id", ondelete="SET NULL"), index=True, nullable=True
    )
    is_positive: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    required_followup: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    feedback_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    predefined_feedback: Mapped[str | None] = mapped_column(String, nullable=True)

    chat_message: Mapped[ChatMessage] = relationship(
        "ChatMessage",
        back_populates="chat_message_feedbacks",
        foreign_keys=[chat_message_id],
    )


class LLMProvider(Base):
    __tablename__ = "llm_provider"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str | None] = mapped_column(String, nullable=True)
    provider: Mapped[str] = mapped_column(String)
    api_key: Mapped[SensitiveValue[str] | None] = mapped_column(
        EncryptedString(), nullable=True
    )
    # Second credential for providers that sign requests with a key pair (Zoom).
    api_secret: Mapped[SensitiveValue[str] | None] = mapped_column(
        EncryptedString(), nullable=True
    )
    api_base: Mapped[str | None] = mapped_column(String, nullable=True)
    api_version: Mapped[str | None] = mapped_column(String, nullable=True)
    # Voice settings (e.g. language, stt_languages, speech_region,
    # default_voice). Kept out of custom_config, which goes to LiteLLM.
    voice_config: Mapped[dict[str, Any] | None] = mapped_column(
        postgresql.JSONB(), nullable=True
    )
    # custom configs that should be passed to the LLM provider at inference time
    # (e.g. `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`, etc. for bedrock)
    custom_config: Mapped[dict[str, str] | None] = mapped_column(
        postgresql.JSONB(), nullable=True
    )

    # Deprecated: use LLMModelFlow with CHAT flow type instead
    default_model_name: Mapped[str | None] = mapped_column(String, nullable=True)

    deployment_name: Mapped[str | None] = mapped_column(String, nullable=True)
    # The deployment serves the provider's image models, so an image call goes
    # to `deployment_name`; otherwise it goes to the deployment named like the
    # model. Set on providers that were made for one image model with its own
    # key (migration a4c7e1f93b20).
    deployment_serves_images: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )

    # Deprecated: use the CHAT model role instead
    is_default_provider: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    # Deprecated: use the IMAGE_PROCESSING model role instead
    is_default_vision_provider: Mapped[bool | None] = mapped_column(Boolean)
    # Deprecated: use LLMModelFlow with VISION flow type instead
    default_vision_model: Mapped[str | None] = mapped_column(String, nullable=True)
    # EE only
    is_public: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    # Auto mode: models, visibility, and defaults are managed by GitHub config
    is_auto_mode: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # The one AI Providers section this row serves; its models carry only that
    # section's capabilities (see PURPOSE_FLOW_TYPES in onyx/llm/capabilities.py).
    purpose: Mapped[LLMProviderPurpose] = mapped_column(
        Enum(LLMProviderPurpose, native_enum=False),
        nullable=False,
        default=LLMProviderPurpose.CHAT,
        server_default=LLMProviderPurpose.CHAT.name,
    )
    groups: Mapped[list["UserGroup"]] = relationship(
        "UserGroup",
        secondary="llm_provider__user_group",
        viewonly=True,
    )
    personas: Mapped[list["Persona"]] = relationship(
        "Persona",
        secondary="llm_provider__persona",
        back_populates="allowed_by_llm_providers",
        viewonly=True,
    )
    model_configurations: Mapped[list["ModelConfiguration"]] = relationship(
        "ModelConfiguration",
        back_populates="llm_provider",
        foreign_keys="ModelConfiguration.llm_provider_id",
    )


class ModelConfiguration(Base):
    __tablename__ = "model_configuration"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    llm_provider_id: Mapped[int] = mapped_column(
        ForeignKey("llm_provider.id", ondelete="CASCADE"),
        nullable=False,
    )
    name: Mapped[str] = mapped_column(String, nullable=False)
    # The model behind an aliased deployment (e.g. "gpt-5" for the Azure
    # deployment "gpt-5-api-version-test"). When set, it is the model's
    # identity for capability, routing and cost decisions.
    base_model: Mapped[str | None] = mapped_column(String, nullable=True)

    # The admin enabled this model on this provider, so model pickers show it
    # (each picker also filters by capability). Column renamed from is_visible
    # in a4c7e1f93b20.
    is_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)

    # Max input tokens can be null when:
    # - The end-user configures models through a "Well Known LLM Provider".
    # - The end-user is configuring a model and chooses not to set a max-input-tokens limit.
    max_input_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)

    # Deprecated: use LLMModelFlow with VISION flow type instead
    supports_image_input: Mapped[bool | None] = mapped_column(Boolean, nullable=True)

    # The name the model shows; null shows `name`. Set from the model's starter
    # name when the row is created unless the save names it, then only by the
    # admin.
    display_name: Mapped[str | None] = mapped_column(String, nullable=True)

    # Deprecated: folded into display_name by migration 7c2e9b1d4f60. Only
    # older Terraform providers read and write it, through the API's
    # `custom_display_name` alias; it drops once they are gone.
    custom_display_name: Mapped[str | None] = mapped_column(String, nullable=True)

    # Never store AUTO in either column, an unset value already means AUTO.
    reasoning_effort_max: Mapped[ReasoningEffort | None] = mapped_column(
        Enum(
            ReasoningEffort,
            native_enum=False,
            values_callable=lambda x: [e.value for e in x],
        ),
        nullable=True,
    )
    reasoning_effort_default: Mapped[ReasoningEffort | None] = mapped_column(
        Enum(
            ReasoningEffort,
            native_enum=False,
            values_callable=lambda x: [e.value for e in x],
        ),
        nullable=True,
    )
    temperature_default: Mapped[float | None] = mapped_column(Float, nullable=True)

    # Virtual entry delegating model selection to a routing layer.
    is_router: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )

    llm_provider: Mapped["LLMProvider"] = relationship(
        "LLMProvider",
        back_populates="model_configurations",
    )

    # Views read llm_model_flow_types for every model, so flows load in one
    # query per batch of models instead of one query per model.
    llm_model_flows: Mapped[list["LLMModelFlow"]] = relationship(
        "LLMModelFlow",
        back_populates="model_configuration",
        cascade="all, delete-orphan",
        passive_deletes=True,
        lazy="selectin",
    )

    @property
    def stored_flow_types(self) -> list[LLMModelFlowType]:
        """The flows stored on this row: the image-generation link, and the
        capabilities of a model the static catalog does not know. Writers
        diff against these; readers use `llm_model_flow_types`."""
        return [flow.llm_model_flow_type for flow in self.llm_model_flows]

    @property
    def llm_model_flow_types(self) -> list[LLMModelFlowType]:
        """What the model can do on this row, resolved by
        `onyx.llm.capabilities.row_model_capabilities`: the static catalog
        first, stored facts only for a model it does not know."""
        from onyx.llm.capabilities import row_model_capabilities

        provider = self.llm_provider
        if provider is None:
            # A row not attached to a provider yet: only its stored flows.
            return self.stored_flow_types
        return sorted(
            row_model_capabilities(
                provider.provider,
                # Unset until the row is flushed; the column defaults to chat.
                provider.purpose or LLMProviderPurpose.CHAT,
                self.name,
                self.stored_flow_types,
                # A saved row's stored flows are its facts, even when empty.
                type_default=False,
            ),
            key=lambda flow: flow.value,
        )


class LLMModelFlow(Base):
    __tablename__ = "llm_model_flow"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)

    llm_model_flow_type: Mapped[LLMModelFlowType] = mapped_column(
        Enum(LLMModelFlowType, native_enum=False), nullable=False
    )
    model_configuration_id: Mapped[int] = mapped_column(
        ForeignKey("model_configuration.id", ondelete="CASCADE"),
        nullable=False,
    )

    model_configuration: Mapped["ModelConfiguration"] = relationship(
        "ModelConfiguration",
        back_populates="llm_model_flows",
    )

    __table_args__ = (
        UniqueConstraint(
            "llm_model_flow_type",
            "model_configuration_id",
            name="uq_model_config_per_llm_model_flow_type",
        ),
    )


class ModelRoleAssignment(Base):
    """The model that holds each deployment role, e.g. the default chat model.
    One row per role; no row, or a null model, leaves the role unassigned.
    Each caller chooses its own fallback when a role is unassigned."""

    __tablename__ = "model_role"

    role: Mapped[ModelRole] = mapped_column(
        Enum(ModelRole, native_enum=False), primary_key=True
    )
    model_configuration_id: Mapped[int | None] = mapped_column(
        ForeignKey("model_configuration.id", ondelete="SET NULL"), nullable=True
    )

    model_configuration: Mapped["ModelConfiguration | None"] = relationship(
        "ModelConfiguration"
    )


class CloudEmbeddingProvider(Base):
    __tablename__ = "embedding_provider"

    provider_type: Mapped[EmbeddingProvider] = mapped_column(
        Enum(EmbeddingProvider), primary_key=True
    )
    api_url: Mapped[str | None] = mapped_column(String, nullable=True)
    api_key: Mapped[SensitiveValue[str] | None] = mapped_column(EncryptedString())
    api_version: Mapped[str | None] = mapped_column(String, nullable=True)
    deployment_name: Mapped[str | None] = mapped_column(String, nullable=True)
    vertex_config: Mapped[VertexEmbeddingConfigDict | None] = mapped_column(
        postgresql.JSONB(), nullable=True
    )

    search_settings: Mapped[list["SearchSettings"]] = relationship(
        "SearchSettings",
        back_populates="cloud_provider",
    )

    def __repr__(self) -> str:
        return f"<EmbeddingProvider(type='{self.provider_type}')>"


class InternetSearchProvider(Base):
    __tablename__ = "internet_search_provider"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String, unique=True, nullable=False)
    provider_type: Mapped[str] = mapped_column(String, nullable=False)
    api_key: Mapped[SensitiveValue[str] | None] = mapped_column(
        EncryptedString(), nullable=True
    )
    config: Mapped[dict[str, str] | None] = mapped_column(
        postgresql.JSONB(), nullable=True
    )
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    time_created: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    time_updated: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    def __repr__(self) -> str:
        return f"<InternetSearchProvider(name='{self.name}', provider_type='{self.provider_type}')>"


class InternetContentProvider(Base):
    __tablename__ = "internet_content_provider"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String, unique=True, nullable=False)
    provider_type: Mapped[str] = mapped_column(String, nullable=False)
    api_key: Mapped[SensitiveValue[str] | None] = mapped_column(
        EncryptedString(), nullable=True
    )
    config: Mapped[WebContentProviderConfig | None] = mapped_column(
        PydanticType(WebContentProviderConfig), nullable=True
    )
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    time_created: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    time_updated: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    def __repr__(self) -> str:
        return f"<InternetContentProvider(name='{self.name}', provider_type='{self.provider_type}')>"


class TracingProviderConfig(Base):
    """Admin-configured tracing provider (Braintrust, Langfuse), one row each.

    api_key holds the Braintrust API key / Langfuse secret key; non-secret settings
    (Braintrust project; Langfuse public_key, host) live in config.
    """

    __tablename__ = "tracing_provider_config"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    provider_type: Mapped[str] = mapped_column(String, unique=True, nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    api_key: Mapped[SensitiveValue[str] | None] = mapped_column(
        EncryptedString(), nullable=True
    )
    config: Mapped[dict[str, str] | None] = mapped_column(
        postgresql.JSONB(), nullable=True
    )
    updated_by_user_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("user.id", ondelete="SET NULL"), nullable=True
    )
    time_created: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    time_updated: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    def __repr__(self) -> str:
        return (
            f"<TracingProviderConfig(provider_type='{self.provider_type}', "
            f"enabled={self.enabled})>"
        )


class DocumentSet(Base):
    __tablename__ = "document_set"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String, unique=True)
    description: Mapped[str | None] = mapped_column(String)
    user_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("user.id", ondelete="CASCADE"), nullable=True
    )
    # Whether changes to the document set have been propagated
    is_up_to_date: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # If `False`, then the document set is not visible to users who are not explicitly
    # given access to it either via the `users` or `groups` relationships
    is_public: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)

    # Last time a user updated this document set
    time_last_modified_by_user: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    connector_credential_pairs: Mapped[list[ConnectorCredentialPair]] = relationship(
        "ConnectorCredentialPair",
        secondary=DocumentSet__ConnectorCredentialPair.__table__,
        primaryjoin=(
            (DocumentSet__ConnectorCredentialPair.document_set_id == id)
            & (DocumentSet__ConnectorCredentialPair.is_current.is_(True))
        ),
        secondaryjoin=(
            DocumentSet__ConnectorCredentialPair.connector_credential_pair_id
            == ConnectorCredentialPair.id
        ),
        back_populates="document_sets",
        overlaps="document_set",
    )
    personas: Mapped[list["Persona"]] = relationship(
        "Persona",
        secondary=Persona__DocumentSet.__table__,
        back_populates="document_sets",
    )
    # Other users with access
    users: Mapped[list[User]] = relationship(
        "User",
        secondary=DocumentSet__User.__table__,
        viewonly=True,
    )
    # EE only
    groups: Mapped[list["UserGroup"]] = relationship(
        "UserGroup",
        secondary="document_set__user_group",
        viewonly=True,
    )
    federated_connectors: Mapped[list["FederatedConnector__DocumentSet"]] = (
        relationship(
            "FederatedConnector__DocumentSet",
            back_populates="document_set",
            cascade="all, delete-orphan",
        )
    )


class Tool(Base):
    __tablename__ = "tool"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    # The name of the tool that the LLM will see
    name: Mapped[str] = mapped_column(String, nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=True)
    # ID of the tool in the codebase, only applies for in-code tools.
    # tools defined via the UI will have this as None
    in_code_tool_id: Mapped[str | None] = mapped_column(String, nullable=True)
    display_name: Mapped[str] = mapped_column(String, nullable=True)

    # OpenAPI scheme for the tool. Only applies to tools defined via the UI.
    openapi_schema: Mapped[dict[str, Any] | None] = mapped_column(
        postgresql.JSONB(), nullable=True
    )
    # MCP tool input schema. Only applies to MCP tools.
    mcp_input_schema: Mapped[dict[str, Any] | None] = mapped_column(
        postgresql.JSONB(), nullable=True
    )
    # MCP tool output schema, when the server declares one. Only applies to MCP tools.
    mcp_output_schema: Mapped[dict[str, Any] | None] = mapped_column(
        postgresql.JSONB(), nullable=True
    )
    # MCP readOnlyHint; NULL when the server gives none. Only applies to MCP tools.
    mcp_read_only: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    custom_headers: Mapped[list[HeaderItemDict] | None] = mapped_column(
        postgresql.JSONB(), nullable=True
    )
    # user who created / owns the tool. Will be None for built-in tools.
    user_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("user.id", ondelete="CASCADE"), nullable=True
    )
    # whether to pass through the user's OAuth token as Authorization header
    passthrough_auth: Mapped[bool] = mapped_column(Boolean, default=False)
    # MCP server this tool is associated with (null for non-MCP tools)
    mcp_server_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("mcp_server.id", ondelete="CASCADE"), nullable=True
    )
    # OAuth configuration for this tool (null for tools without OAuth)
    oauth_config_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("oauth_config.id", ondelete="SET NULL"), nullable=True
    )
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)

    user: Mapped[User | None] = relationship("User", back_populates="custom_tools")
    # Relationship to Persona through the association table
    personas: Mapped[list["Persona"]] = relationship(
        "Persona",
        secondary=Persona__Tool.__table__,
        back_populates="tools",
    )
    # MCP server relationship
    mcp_server: Mapped["MCPServer | None"] = relationship(
        "MCPServer", back_populates="current_actions"
    )


class OAuthConfig(Base):
    """OAuth provider configuration that can be shared across multiple tools"""

    __tablename__ = "oauth_config"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String, unique=True, nullable=False)

    # OAuth provider endpoints
    authorization_url: Mapped[str] = mapped_column(Text, nullable=False)
    token_url: Mapped[str] = mapped_column(Text, nullable=False)

    # Client credentials (encrypted)
    client_id: Mapped[SensitiveValue[str] | None] = mapped_column(
        EncryptedString(), nullable=False
    )
    client_secret: Mapped[SensitiveValue[str] | None] = mapped_column(
        EncryptedString(), nullable=False
    )

    # Optional configurations
    scopes: Mapped[list[str] | None] = mapped_column(postgresql.JSONB(), nullable=True)
    additional_params: Mapped[dict[str, Any] | None] = mapped_column(
        postgresql.JSONB(), nullable=True
    )
    supports_pkce: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )

    # Metadata
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )


class StarterMessage(BaseModel):
    """Starter message for a persona."""

    name: str
    message: str


class Persona__PersonaLabel(Base):
    __tablename__ = "persona__persona_label"

    persona_id: Mapped[int] = mapped_column(ForeignKey("persona.id"), primary_key=True)
    persona_label_id: Mapped[int] = mapped_column(
        ForeignKey("persona_label.id", ondelete="CASCADE"), primary_key=True
    )


class Persona(Base):
    __tablename__ = "persona"

    id: Mapped[int] = mapped_column(primary_key=True)
    # Owner user. SET NULL (not CASCADE) so deleting a user orphans their
    # personas for the admins instead of destroying them.
    user_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("user.id", ondelete="SET NULL"), nullable=True
    )
    # Owner group (EE). Mutually exclusive with user_id — a persona is owned
    # by exactly one user XOR one group; both NULL on a non-builtin persona
    # means ownership rests with the admins (orphaned).
    owner_group_id: Mapped[int | None] = mapped_column(
        ForeignKey("user_group.id", ondelete="SET NULL"), nullable=True
    )
    name: Mapped[str] = mapped_column(String)
    description: Mapped[str] = mapped_column(String)

    # Canonical FK encoding both provider and model for the persona's LLM override.
    # NOTE: only applied on actual response generation — not used for auto-detected
    # time filters, relevance filters, etc.
    default_model_configuration_id: Mapped[int | None] = mapped_column(
        Integer,
        ForeignKey("model_configuration.id", ondelete="SET NULL"),
        nullable=True,
    )
    default_model_configuration: Mapped["ModelConfiguration | None"] = relationship(
        "ModelConfiguration",
        foreign_keys=[default_model_configuration_id],
        lazy="select",
    )

    starter_messages: Mapped[list[StarterMessage] | None] = mapped_column(
        PydanticListType(StarterMessage), nullable=True
    )
    search_start_date: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )
    # Built-in personas are configured via backend during deployment
    # Treated specially (cannot be user edited etc.)
    builtin_persona: Mapped[bool] = mapped_column(Boolean, default=False)

    # The organization setting of a public agent. A private agent reaches
    # only its owners and shares, whatever this holds.
    installation_policy: Mapped[PluginInstallationPolicy] = mapped_column(
        Enum(PluginInstallationPolicy, native_enum=False),
        nullable=False,
        default=PluginInstallationPolicy.AVAILABLE,
        server_default=PluginInstallationPolicy.AVAILABLE.value,
    )
    # controls the ordering of personas in the UI
    # higher priority personas are displayed first, ties are resolved by the ID,
    # where lower value IDs (e.g. created earlier) are displayed first
    display_priority: Mapped[int | None] = mapped_column(
        Integer, nullable=True, default=None
    )
    deleted: Mapped[bool] = mapped_column(Boolean, default=False)

    # Custom Agent Prompt
    system_prompt: Mapped[str | None] = mapped_column(
        String(length=PROMPT_LENGTH), nullable=True
    )
    replace_base_system_prompt: Mapped[bool] = mapped_column(Boolean, default=False)
    task_prompt: Mapped[str | None] = mapped_column(
        String(length=PROMPT_LENGTH), nullable=True
    )
    datetime_aware: Mapped[bool] = mapped_column(Boolean, default=True)
    # Onyx can call the agent as a subagent.
    allow_delegation: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )

    uploaded_image_id: Mapped[str | None] = mapped_column(String, nullable=True)
    icon_name: Mapped[str | None] = mapped_column(String, nullable=True)

    # These are only defaults, users can select from all if desired
    document_sets: Mapped[list[DocumentSet]] = relationship(
        "DocumentSet",
        secondary=Persona__DocumentSet.__table__,
        back_populates="personas",
    )
    tools: Mapped[list[Tool]] = relationship(
        "Tool",
        secondary=Persona__Tool.__table__,
        back_populates="personas",
    )
    # Owner
    user: Mapped[User | None] = relationship(
        "User", back_populates="personas", foreign_keys=[user_id]
    )
    # Owner group (EE) — distinct from `groups` (share rows)
    owner_group: Mapped["UserGroup | None"] = relationship(
        "UserGroup", foreign_keys=[owner_group_id]
    )
    # Other users with access
    users: Mapped[list[User]] = relationship(
        "User",
        secondary=Persona__User.__table__,
        viewonly=True,
        overlaps="user_shares",
    )
    # Share rows with permission levels (association objects)
    user_shares: Mapped[list[Persona__User]] = relationship(
        "Persona__User",
        viewonly=True,
        overlaps="users",
    )
    group_shares: Mapped[list["Persona__UserGroup"]] = relationship(
        "Persona__UserGroup",
        viewonly=True,
        overlaps="groups",
    )
    # EE only
    is_public: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    # Level granted to the whole org when is_public is True
    public_permission: Mapped[PersonaSharePermission] = mapped_column(
        Enum(PersonaSharePermission, native_enum=False),
        nullable=False,
        default=PersonaSharePermission.VIEWER,
        server_default=PersonaSharePermission.VIEWER.value,
    )
    groups: Mapped[list["UserGroup"]] = relationship(
        "UserGroup",
        secondary="persona__user_group",
        viewonly=True,
        overlaps="group_shares",
    )
    allowed_by_llm_providers: Mapped[list["LLMProvider"]] = relationship(
        "LLMProvider",
        secondary="llm_provider__persona",
        back_populates="personas",
        viewonly=True,
    )
    # Relationship to UserFile
    user_files: Mapped[list["UserFile"]] = relationship(
        "UserFile",
        secondary="persona__user_file",
        back_populates="assistants",
    )
    labels: Mapped[list["PersonaLabel"]] = relationship(
        "PersonaLabel",
        secondary=Persona__PersonaLabel.__table__,
        back_populates="personas",
    )
    # Hierarchy nodes attached to this persona for scoped search
    hierarchy_nodes: Mapped[list["HierarchyNode"]] = relationship(
        "HierarchyNode",
        secondary="persona__hierarchy_node",
        back_populates="personas",
    )
    # Individual documents attached to this persona for scoped search
    attached_documents: Mapped[list["Document"]] = relationship(
        "Document",
        secondary="persona__document",
        back_populates="attached_personas",
    )

    # Default personas loaded via yaml cannot have the same name
    __table_args__ = (
        Index(
            "_builtin_persona_name_idx",
            "name",
            unique=True,
            postgresql_where=(builtin_persona == True),  # noqa: E712
        ),
        CheckConstraint(
            "user_id IS NULL OR owner_group_id IS NULL",
            name="ck_persona_single_owner",
        ),
    )


class Persona__UserFile(Base):
    __tablename__ = "persona__user_file"

    persona_id: Mapped[int] = mapped_column(
        ForeignKey("persona.id", ondelete="CASCADE"), primary_key=True
    )
    user_file_id: Mapped[UUID] = mapped_column(
        ForeignKey("user_file.id", ondelete="CASCADE"), primary_key=True
    )


class Persona__HierarchyNode(Base):
    """Association table linking personas to hierarchy nodes.

    This allows assistants to be configured with specific hierarchy nodes
    (folders, spaces, channels, etc.) for scoped search/retrieval.
    """

    __tablename__ = "persona__hierarchy_node"

    persona_id: Mapped[int] = mapped_column(
        ForeignKey("persona.id", ondelete="CASCADE"), primary_key=True
    )
    hierarchy_node_id: Mapped[int] = mapped_column(
        ForeignKey("hierarchy_node.id", ondelete="CASCADE"), primary_key=True
    )


class Persona__Document(Base):
    """Association table linking personas to individual documents.

    This allows assistants to be configured with specific documents
    for scoped search/retrieval. Complements hierarchy_nodes which
    allow attaching folders/spaces.
    """

    __tablename__ = "persona__document"

    persona_id: Mapped[int] = mapped_column(
        ForeignKey("persona.id", ondelete="CASCADE"), primary_key=True
    )
    document_id: Mapped[str] = mapped_column(
        ForeignKey("document.id", ondelete="CASCADE"), primary_key=True
    )


class PersonaLabel(Base):
    __tablename__ = "persona_label"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String, unique=True)
    personas: Mapped[list["Persona"]] = relationship(
        "Persona",
        secondary=Persona__PersonaLabel.__table__,
        back_populates="labels",
    )


class Assistant__UserSpecificConfig(Base):
    __tablename__ = "assistant__user_specific_config"

    assistant_id: Mapped[int] = mapped_column(
        ForeignKey("persona.id", ondelete="CASCADE"), primary_key=True
    )
    user_id: Mapped[UUID] = mapped_column(
        ForeignKey("user.id", ondelete="CASCADE"), primary_key=True
    )
    disabled_tool_ids: Mapped[list[int]] = mapped_column(
        postgresql.ARRAY(Integer), nullable=False
    )
    disabled_integration_ids: Mapped[list[int]] = mapped_column(
        postgresql.ARRAY(Integer), nullable=False, server_default="{}"
    )


AllowedAnswerFilters = (
    Literal["well_answered_postfilter"] | Literal["questionmark_prefilter"]
)


class ChannelConfig(TypedDict):
    """NOTE: is a `TypedDict` so it can be used as a type hint for a JSONB column
    in Postgres"""

    channel_name: str | None  # None for default channel config
    respond_tag_only: NotRequired[bool]  # defaults to False
    respond_to_bots: NotRequired[bool]  # defaults to False
    require_tag_in_threads: NotRequired[bool]
    is_ephemeral: NotRequired[bool]  # defaults to False
    respond_member_group_list: NotRequired[list[str]]
    answer_filters: NotRequired[list[AllowedAnswerFilters]]
    # If None then no follow up
    # If empty list, follow up with no tags
    follow_up_tags: NotRequired[list[str]]
    show_continue_in_web_ui: NotRequired[bool]  # defaults to False
    disabled: NotRequired[bool]  # defaults to False


class SlackChannelConfig(Base):
    __tablename__ = "slack_channel_config"

    id: Mapped[int] = mapped_column(primary_key=True)
    slack_bot_id: Mapped[int] = mapped_column(
        ForeignKey("slack_bot.id"), nullable=False
    )
    persona_id: Mapped[int | None] = mapped_column(
        ForeignKey("persona.id"), nullable=True
    )
    channel_config: Mapped[ChannelConfig] = mapped_column(
        postgresql.JSONB(), nullable=False
    )

    enable_auto_filters: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False
    )

    is_default: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)

    persona: Mapped[Persona | None] = relationship("Persona")

    slack_bot: Mapped["SlackBot"] = relationship(
        "SlackBot",
        back_populates="slack_channel_configs",
    )
    standard_answer_categories: Mapped[list["StandardAnswerCategory"]] = relationship(
        "StandardAnswerCategory",
        secondary=SlackChannelConfig__StandardAnswerCategory.__table__,
        back_populates="slack_channel_configs",
    )

    __table_args__ = (
        UniqueConstraint(
            "slack_bot_id",
            "is_default",
            name="uq_slack_channel_config_slack_bot_id_default",
        ),
        Index(
            "ix_slack_channel_config_slack_bot_id_default",
            "slack_bot_id",
            "is_default",
            unique=True,
            postgresql_where=text("is_default IS TRUE"),
        ),
    )


class SlackBot(Base):
    __tablename__ = "slack_bot"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)

    bot_token: Mapped[SensitiveValue[str] | None] = mapped_column(
        EncryptedString(), unique=True
    )
    app_token: Mapped[SensitiveValue[str] | None] = mapped_column(
        EncryptedString(), unique=True
    )
    user_token: Mapped[SensitiveValue[str] | None] = mapped_column(
        EncryptedString(), nullable=True
    )

    slack_channel_configs: Mapped[list[SlackChannelConfig]] = relationship(
        "SlackChannelConfig",
        back_populates="slack_bot",
        cascade="all, delete-orphan",
    )


class DiscordBotConfig(Base):
    """Global Discord bot configuration (one per tenant).

    Stores the bot token when not provided via DISCORD_BOT_TOKEN env var.
    Uses a fixed ID with check constraint to enforce only one row per tenant.
    """

    __tablename__ = "discord_bot_config"

    id: Mapped[str] = mapped_column(
        String, primary_key=True, server_default=text("'SINGLETON'")
    )
    bot_token: Mapped[SensitiveValue[str] | None] = mapped_column(
        EncryptedString(), nullable=False
    )
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class DiscordGuildConfig(Base):
    """Configuration for a Discord guild (server) connected to this tenant.

    registration_key is a one-time key used to link a Discord server to this tenant.
    Format: discord_<tenant_id>.<random_token>
    guild_id is NULL until the Discord admin runs !register with the key.
    """

    __tablename__ = "discord_guild_config"

    id: Mapped[int] = mapped_column(primary_key=True)

    # Discord snowflake - NULL until registered via command in Discord
    guild_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True, unique=True)
    guild_name: Mapped[str | None] = mapped_column(String(256), nullable=True)

    # One-time registration key: discord_<tenant_id>.<random_token>
    registration_key: Mapped[str] = mapped_column(String, unique=True, nullable=False)

    registered_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    # Configuration
    default_persona_id: Mapped[int | None] = mapped_column(
        ForeignKey("persona.id", ondelete="SET NULL"), nullable=True
    )
    enabled: Mapped[bool] = mapped_column(
        Boolean, server_default=text("true"), nullable=False
    )

    # Relationships
    default_persona: Mapped["Persona | None"] = relationship(
        "Persona", foreign_keys=[default_persona_id]
    )
    channels: Mapped[list["DiscordChannelConfig"]] = relationship(
        back_populates="guild_config", cascade="all, delete-orphan"
    )


class DiscordChannelConfig(Base):
    """Per-channel configuration for Discord bot behavior.

    Used to whitelist specific channels and configure per-channel behavior.
    """

    __tablename__ = "discord_channel_config"

    id: Mapped[int] = mapped_column(primary_key=True)
    guild_config_id: Mapped[int] = mapped_column(
        ForeignKey("discord_guild_config.id", ondelete="CASCADE"), nullable=False
    )

    # Discord snowflake
    channel_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    channel_name: Mapped[str] = mapped_column(String(), nullable=False)

    # Channel type from Discord (text, forum)
    channel_type: Mapped[str] = mapped_column(
        String(20), server_default=text("'text'"), nullable=False
    )

    # True if @everyone cannot view the channel
    is_private: Mapped[bool] = mapped_column(
        Boolean, server_default=text("false"), nullable=False
    )

    # If true, bot only responds to messages in threads
    # Otherwise, will reply in channel
    thread_only_mode: Mapped[bool] = mapped_column(
        Boolean, server_default=text("false"), nullable=False
    )

    # If true (default), bot only responds when @mentioned
    # If false, bot responds to ALL messages in this channel
    require_bot_invocation: Mapped[bool] = mapped_column(
        Boolean, server_default=text("true"), nullable=False
    )

    # Override the guild's default persona for this channel
    persona_override_id: Mapped[int | None] = mapped_column(
        ForeignKey("persona.id", ondelete="SET NULL"), nullable=True
    )

    enabled: Mapped[bool] = mapped_column(
        Boolean, server_default=text("false"), nullable=False
    )

    # Relationships
    guild_config: Mapped["DiscordGuildConfig"] = relationship(back_populates="channels")
    persona_override: Mapped["Persona | None"] = relationship()

    # Constraints
    __table_args__ = (
        UniqueConstraint(
            "guild_config_id", "channel_id", name="uq_discord_channel_guild_channel"
        ),
    )


class Milestone(Base):
    # This table is used to track significant events for a deployment towards finding value
    # The table is currently not used for features but it may be used in the future to inform
    # users about the product features and encourage usage/exploration.
    __tablename__ = "milestone"

    id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), primary_key=True, default=uuid4
    )
    user_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("user.id", ondelete="CASCADE"), nullable=True
    )
    event_type: Mapped[MilestoneRecordType] = mapped_column(String)
    # Need to track counts and specific ids of certain events to know if the Milestone has been reached
    event_tracker: Mapped[dict | None] = mapped_column(
        postgresql.JSONB(), nullable=True
    )
    time_created: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    user: Mapped[User | None] = relationship("User")

    __table_args__ = (UniqueConstraint("event_type", name="uq_milestone_event_type"),)


class TaskQueueState(Base):
    # Currently refers to Celery Tasks
    __tablename__ = "task_queue_jobs"

    id: Mapped[int] = mapped_column(primary_key=True)
    # Celery task id. currently only for readability/diagnostics
    task_id: Mapped[str] = mapped_column(String)
    # For any job type, this would be the same
    task_name: Mapped[str] = mapped_column(String)
    # Note that if the task dies, this won't necessarily be marked FAILED correctly
    status: Mapped[TaskStatus] = mapped_column(Enum(TaskStatus, native_enum=False))
    start_time: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True)
    )
    register_time: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    # What the requestor asked for, so a page can describe a job that still
    # runs. The owner of the job type gives it a shape.
    details: Mapped[dict[str, Any] | None] = mapped_column(PGJSONB, nullable=True)


class KVStore(Base):
    __tablename__ = "key_value_store"

    key: Mapped[str] = mapped_column(String, primary_key=True)
    value: Mapped[JSON_ro] = mapped_column(postgresql.JSONB(), nullable=True)
    # TODO(cleanup): legacy, do not write. Nothing writes it anymore (the encrypt
    # flag is gone); the only reader is the load() fallback for rows written
    # before that, when value was null. Slated for a drop migration in a later
    # release, held back so the drop rolls out after every pod is on this release.
    # Deferred so it is never SELECTed eagerly, which is what makes that drop safe.
    encrypted_value: Mapped[SensitiveValue[dict[str, Any]] | None] = mapped_column(
        EncryptedJson(), nullable=True, deferred=True
    )


def _release_prior_email_claim(
    email: str, connection: Connection, *, user_id: UUID | None = None
) -> None:
    """Revoke the alias grant when a different identity takes the address.

    A prior address keeps granting its former holder access, so it has to stop
    the moment it legitimately belongs to someone else.
    """
    normalized_email = email.lower()
    release = (
        update(User)
        .where(User.prior_emails.contains([normalized_email]))
        .values(prior_emails=func.array_remove(User.prior_emails, normalized_email))
    )
    if user_id is not None:
        release = release.where(User.id != user_id)  # ty: ignore[invalid-argument-type]

    connection.execute(release)


# Claiming an address anywhere revokes it as anyone else's alias.
@event.listens_for(User, "before_insert")
def _release_inserted_user_email(
    mapper: Mapper,  # noqa: ARG001
    connection: Connection,
    target: User,
) -> None:
    _release_prior_email_claim(target.email, connection)


@event.listens_for(User, "before_update")
def _release_updated_user_email(
    mapper: Mapper,  # noqa: ARG001
    connection: Connection,
    target: User,
) -> None:
    if inspect(target).attrs.email.history.has_changes():
        _release_prior_email_claim(target.email, connection, user_id=target.id)


class EncryptedKeyValueStore(Base):
    """Encrypted-at-rest key/value storage for instance-level secrets. Postgres
    only, never cached, so secrets stay out of Redis."""

    __tablename__ = "encrypted_key_value_store"

    key: Mapped[str] = mapped_column(String, primary_key=True)
    value: Mapped[SensitiveValue[dict[str, Any]]] = mapped_column(
        EncryptedJson(), nullable=False
    )


class SecuritySettings(Base):
    """Per-tenant runtime overrides for env-derived security settings.

    Singleton row (boolean PK pinned to ``true`` via CHECK). Every column is
    an override — ``None`` == "fall back to env default".
    """

    __tablename__ = "security_settings"

    id: Mapped[bool] = mapped_column(
        Boolean, primary_key=True, default=True, server_default=true()
    )

    user_directory_admin_only: Mapped[bool | None] = mapped_column(
        Boolean, nullable=True, default=None
    )
    track_external_idp_expiry: Mapped[bool | None] = mapped_column(
        Boolean, nullable=True, default=None
    )
    # Stored as the IncognitoAvailability value (e.g. "groups"). None falls
    # back to the off-by-default env behavior.
    incognito_availability: Mapped[IncognitoAvailability | None] = mapped_column(
        Enum(
            IncognitoAvailability,
            native_enum=False,
            values_callable=lambda x: [e.value for e in x],
        ),
        nullable=True,
        default=None,
    )
    # What new incognito sessions pin. None falls back to usage_only.
    incognito_record_mode: Mapped[IncognitoRecordMode | None] = mapped_column(
        Enum(
            IncognitoRecordMode,
            native_enum=False,
            values_callable=lambda x: [e.value for e in x],
        ),
        nullable=True,
        default=None,
    )
    # Stored as the SSRFProtectionLevel value (e.g. "validate_all"); None falls
    # back to the level derived from the legacy SSRF env vars.
    ssrf_protection_level: Mapped[SSRFProtectionLevel | None] = mapped_column(
        Enum(
            SSRFProtectionLevel,
            native_enum=False,
            values_callable=lambda x: [e.value for e in x],
        ),
        nullable=True,
        default=None,
    )
    mask_credential_prefix: Mapped[bool | None] = mapped_column(
        Boolean, nullable=True, default=None
    )
    llm_custom_config_env_injection: Mapped[bool | None] = mapped_column(
        Boolean, nullable=True, default=None
    )
    # Lets synced connectors narrow document access to chosen user groups.
    allow_connector_group_restrictions: Mapped[bool | None] = mapped_column(
        Boolean, nullable=True, default=None
    )
    # Lets connector checks return what they find (spaces, drives, counts).
    allow_connector_check_findings: Mapped[bool | None] = mapped_column(
        Boolean, nullable=True, default=None
    )
    # AuditEventCategory values; None falls back to the default categories.
    audit_event_categories: Mapped[list[str] | None] = mapped_column(
        postgresql.ARRAY(String), nullable=True, default=None
    )
    audit_include_query_text: Mapped[bool | None] = mapped_column(
        Boolean, nullable=True, default=None
    )
    valid_email_domains: Mapped[list[str] | None] = mapped_column(
        postgresql.ARRAY(String), nullable=True, default=None
    )
    password_min_length: Mapped[int | None] = mapped_column(
        Integer, nullable=True, default=None
    )
    password_max_length: Mapped[int | None] = mapped_column(
        Integer, nullable=True, default=None
    )
    password_require_uppercase: Mapped[bool | None] = mapped_column(
        Boolean, nullable=True, default=None
    )
    password_require_lowercase: Mapped[bool | None] = mapped_column(
        Boolean, nullable=True, default=None
    )
    password_require_digit: Mapped[bool | None] = mapped_column(
        Boolean, nullable=True, default=None
    )
    password_require_special_char: Mapped[bool | None] = mapped_column(
        Boolean, nullable=True, default=None
    )
    jwt_public_key_url: Mapped[str | None] = mapped_column(
        String, nullable=True, default=None
    )
    jwt_expected_audience: Mapped[str | None] = mapped_column(
        String, nullable=True, default=None
    )
    jwt_expected_issuer: Mapped[str | None] = mapped_column(
        String, nullable=True, default=None
    )
    __table_args__ = (
        CheckConstraint("id = true", name="ck_security_settings_singleton"),
        # Only catches min > max when both are explicitly overridden; the
        # mixed-with-env case is enforced at the application layer.
        CheckConstraint(
            "password_min_length IS NULL "
            "OR password_max_length IS NULL "
            "OR password_min_length <= password_max_length",
            name="ck_security_settings_pw_length_range",
        ),
    )


class FileRecord(Base):
    __tablename__ = "file_record"

    # Internal file ID, must be unique across all files.
    file_id: Mapped[str] = mapped_column(String, primary_key=True)

    display_name: Mapped[str] = mapped_column(String, nullable=True)
    file_origin: Mapped[FileOrigin] = mapped_column(Enum(FileOrigin, native_enum=False))
    file_type: Mapped[str] = mapped_column(String, default="text/plain")
    file_metadata: Mapped[JSON_ro] = mapped_column(postgresql.JSONB(), nullable=True)

    # External storage support (S3, MinIO, Azure Blob, etc.)
    bucket_name: Mapped[str] = mapped_column(String)
    object_key: Mapped[str] = mapped_column(String)

    # Size of the stored content in bytes. NULL for rows written before this
    # column existed (size unknown without a per-object storage lookup);
    # -1 when the backing object was confirmed missing at lookup time
    # (terminal - listings stop re-probing the object store).
    file_size: Mapped[int | None] = mapped_column(BigInteger, nullable=True)

    # Timestamps for external storage
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    # The legacy copy looks records up by object, once per copied file.
    __table_args__ = (
        Index("ix_file_record_bucket_name_object_key", "bucket_name", "object_key"),
        # Staged connector uploads (see STAGED_FOR_CC_PAIR_METADATA_KEY).
        Index(
            "ix_file_record_staged_connector_files",
            "created_at",
            postgresql_where=text("file_metadata ? 'staged_for_cc_pair_id'"),
        ),
    )


class FileContent(Base):
    """Stores file content in PostgreSQL using Large Objects.
    Used when FILE_STORE_BACKEND=postgres to avoid needing S3/MinIO."""

    __tablename__ = "file_content"

    file_id: Mapped[str] = mapped_column(
        String,
        ForeignKey("file_record.file_id", ondelete="CASCADE"),
        primary_key=True,
    )
    # PostgreSQL Large Object OID referencing pg_largeobject
    lobj_oid: Mapped[int] = mapped_column(BigInteger, nullable=False)
    file_size: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)


class ChatArtifact(Base):
    """A file that the model published from its sandbox (artifact_operations) into a
    root chat, across its versions (ChatArtifactVersion): every publish of one
    VM path in the chat. Its files inherit the chat's access, and a hard chat
    delete deletes them
    (db/chat.py:delete_messages_and_files_from_chat_session) before the
    cascade from the chat removes the rows. Its newest available version is
    one search document, visible only to the owner; every path that removes
    the row or deletes its chat removes the document after its commit
    (indexing/chat_artifact_index.py:delete_chat_artifacts_from_index)."""

    __tablename__ = "chat_artifact"
    __table_args__ = (
        # Also the index of the chat's artifacts
        UniqueConstraint("chat_session_id", "path"),
        # The user's artifacts by latest change (library_list).
        Index(
            "ix_chat_artifact_user_id_updated_at",
            "user_id",
            desc("updated_at"),
        ),
        # The artifacts that the indexing beat sends.
        Index(
            "ix_chat_artifact_index_pending",
            "id",
            postgresql_where=text("index_status = 'PENDING'"),
        ),
    )

    id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), primary_key=True, default=uuid4
    )
    # The root chat: a subagent run publishes into its root chat.
    chat_session_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("chat_session.id", ondelete="CASCADE"),
        nullable=False,
    )
    # The chat's owner
    user_id: Mapped[UUID] = mapped_column(
        ForeignKey("user.id", ondelete="CASCADE"), nullable=False
    )
    # The absolute, normalized VM path
    path: Mapped[str] = mapped_column(Text, nullable=False)
    # The name that a rename gave it; NULL: the newest available version's
    # file name (db/chat.py:_newest_available_version reads the effective
    # name).
    name: Mapped[str | None] = mapped_column(String, nullable=True)
    # The first publish
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    # The latest change (publish or rename)
    updated_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    # The search index's copy of the newest available version. Every publish
    # sets PENDING (save_chat_artifact), the indexing task sets INDEXED
    # (background/celery/tasks/chat_artifact_indexing), and a chat delete sets
    # REMOVED (stop_indexing_chat_artifacts__no_commit).
    index_status: Mapped[ChatArtifactIndexStatus] = mapped_column(
        Enum(
            ChatArtifactIndexStatus,
            native_enum=False,
            name="chatartifactindexstatus",
        ),
        nullable=False,
        server_default=ChatArtifactIndexStatus.PENDING.value,
    )
    # Pickups by the indexing task since the latest change. Counted before the
    # slow work, so a worker the kernel kills mid-file still spent one.
    index_attempts: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=text("0")
    )


class ChatArtifactVersion(Base):
    """One publish of a ChatArtifact: its file, numbered from 1 in publish
    order."""

    __tablename__ = "chat_artifact_version"

    artifact_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("chat_artifact.id", ondelete="CASCADE"),
        primary_key=True,
    )
    version: Mapped[int] = mapped_column(Integer, primary_key=True)
    file_id: Mapped[str] = mapped_column(
        String,
        ForeignKey("file_record.file_id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
    )
    title: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Why the version exists, at most VERSION_REASON_MAX_CHARS
    # (sandbox/models.py), as a replace, an update or a restore gave it.
    version_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    # A JPEG of the file's first page (FileOrigin.CHAT_ARTIFACT_THUMBNAIL),
    # with the version's access and deletes. A version stays valid without
    # it, so a deleted thumbnail only clears the link.
    thumbnail_file_id: Mapped[str | None] = mapped_column(
        String,
        ForeignKey("file_record.file_id", ondelete="SET NULL"),
        nullable=True,
        unique=True,
    )
    # The PDF of a PowerPoint or Word file (FileOrigin.CHAT_FILE_PREVIEW),
    # from the render of its thumbnail or of its first conversion, with the
    # version's deletes. Served only through the file's own preview requests
    # (`GET /chat/file/{file_id}?preview=pdf`, `POST .../preview`).
    preview_file_id: Mapped[str | None] = mapped_column(
        String,
        ForeignKey("file_record.file_id", ondelete="SET NULL"),
        nullable=True,
        unique=True,
    )
    # The user who published it, with no foreign key: the id of a deleted
    # account stays. NULL for a version of an earlier release.
    published_by: Mapped[UUID | None] = mapped_column(
        PGUUID(as_uuid=True), nullable=True
    )
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class HostedPage(Base):
    """A ChatArtifact that its owner hosts as a page
    (GET /chat/pages/{artifact_id})."""

    __tablename__ = "hosted_page"

    artifact_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("chat_artifact.id", ondelete="CASCADE"),
        primary_key=True,
    )
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    # When a person last opened the page. NULL: nobody has since it was hosted.
    last_opened_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # When its owner was warned that the unused page will be deleted. NULL:
    # no warning stands.
    expiry_warned_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # The revision of the last change to the page's saved data. The next
    # change takes the next number. A new row starts at its time in
    # microseconds, so a file that is hosted again repeats no revision.
    data_revision: Mapped[int] = mapped_column(
        BigInteger,
        nullable=False,
        # Written as Postgres stores it, so the model matches the table.
        server_default=text(
            "((EXTRACT(epoch FROM clock_timestamp()) * (1000000)::numeric))::bigint"
        ),
    )


class HostedPageData(Base):
    """A named value of a hosted page's saved data. It belongs to the page,
    not to a version of it."""

    __tablename__ = "hosted_page_data"

    artifact_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("hosted_page.artifact_id", ondelete="CASCADE"),
        primary_key=True,
    )
    name: Mapped[str] = mapped_column(String(128), primary_key=True)
    # JSON text. JSONB cannot hold the \u0000 that a JSON string can.
    value: Mapped[str] = mapped_column(Text, nullable=False)
    # The bytes of `value`, so the page's total needs no read of the values.
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    revision: Mapped[int] = mapped_column(BigInteger, nullable=False)
    # Who made the last write. NULL: that user was deleted.
    updated_by: Mapped[UUID | None] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("user.id", ondelete="SET NULL"),
        nullable=True,
    )
    updated_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class HostedPage__User(Base):
    """A share of a hosted page with one user. The owner has no row."""

    __tablename__ = "hosted_page__user"

    artifact_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("hosted_page.artifact_id", ondelete="CASCADE"),
        primary_key=True,
    )
    user_id: Mapped[UUID] = mapped_column(
        ForeignKey("user.id", ondelete="CASCADE"), primary_key=True
    )
    # VIEWER, COMMENTER or EDITOR, never OWNER.
    role: Mapped[HostedPageRole] = mapped_column(
        Enum(HostedPageRole, native_enum=False, length=20), nullable=False
    )
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    __table_args__ = (Index("ix_hosted_page__user_user_id", "user_id"),)


class HostedPage__UserGroup(Base):
    """A share of a hosted page with one user group, an Enterprise feature.
    Never a default group."""

    __tablename__ = "hosted_page__user_group"

    artifact_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("hosted_page.artifact_id", ondelete="CASCADE"),
        primary_key=True,
    )
    user_group_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("user_group.id", ondelete="CASCADE"), primary_key=True
    )
    # VIEWER, COMMENTER or EDITOR, never OWNER.
    role: Mapped[HostedPageRole] = mapped_column(
        Enum(HostedPageRole, native_enum=False, length=20), nullable=False
    )
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    __table_args__ = (
        Index("ix_hosted_page__user_group_user_group_id", "user_group_id"),
    )


class User__PinnedHostedPage(Base):
    """A hosted page that a user pinned to their sidebar. The row stays when
    the user loses access to the page, and the sidebar leaves it out."""

    __tablename__ = "user__pinned_hosted_page"

    user_id: Mapped[UUID] = mapped_column(
        ForeignKey("user.id", ondelete="CASCADE"), primary_key=True
    )
    artifact_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("hosted_page.artifact_id", ondelete="CASCADE"),
        primary_key=True,
    )
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    __table_args__ = (Index("ix_user__pinned_hosted_page_artifact_id", "artifact_id"),)


class HostedPageRequest(Base):
    """One data request of one version of a hosted page: a read action of an
    integration with fixed arguments. The page asks for it by `name`, and it
    runs on the login of the page's owner."""

    __tablename__ = "hosted_page_request"

    artifact_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True)
    version: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String, primary_key=True)
    # NULL: the action was deleted. The row stays, so the page gets a stopped
    # request and not an unknown one.
    integration_action_id: Mapped[int | None] = mapped_column(
        Integer,
        ForeignKey("integration_action.id", ondelete="SET NULL"),
        nullable=True,
    )
    arguments: Mapped[dict[str, JsonValue]] = mapped_column(PGJSONB, nullable=False)
    # The page's owner whose login the list was approved for. NULL after a
    # hand-over, until the new owner turns the list on. No foreign key: an id
    # that is gone matches no owner, as NULL does.
    owner_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), nullable=True)
    # What the publish saw of the action and of the owner's own sign-in. The
    # request stops when one of them differs now.
    definition_hash: Mapped[str] = mapped_column(String, nullable=False)
    connection_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    connection_enabled_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["artifact_id", "version"],
            ["chat_artifact_version.artifact_id", "chat_artifact_version.version"],
            ondelete="CASCADE",
        ),
        Index("ix_hosted_page_request_integration_action_id", "integration_action_id"),
    )


class HostedPageComment(Base):
    """A comment on a hosted page as a whole. It belongs to the page and to
    no version, so a new version of the page keeps it."""

    __tablename__ = "hosted_page_comment"

    id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), primary_key=True, default=uuid4
    )
    artifact_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey(
            "hosted_page.artifact_id",
            ondelete="CASCADE",
            name="hosted_page_comment_artifact_id_fkey",
        ),
        nullable=False,
    )
    # NULL: the author's account was deleted. The comment stays for the
    # page's other readers.
    author_user_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("user.id", ondelete="SET NULL"), nullable=True
    )
    content: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    # NULL: the comment is open.
    resolved_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # NULL for an open comment, and for a resolved one whose resolver's
    # account was deleted.
    resolved_by_user_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("user.id", ondelete="SET NULL"), nullable=True
    )

    __table_args__ = (
        Index(
            "ix_hosted_page_comment_artifact_id_created_at",
            "artifact_id",
            "created_at",
        ),
        # These two back the SET NULL when a user is deleted.
        Index("ix_hosted_page_comment_author_user_id", "author_user_id"),
        Index(
            "ix_hosted_page_comment_resolved_by_user_id",
            "resolved_by_user_id",
            postgresql_where=text("resolved_by_user_id IS NOT NULL"),
        ),
    )


class Skill(Base):
    """Rows that earlier releases read, built-in and custom. No code reads or
    writes them: a built-in comes from ``onyx.skills.built_in`` and a custom
    skill is a plugin. Some columns are not mapped (``alembic/env.py``)."""

    __tablename__ = "skill"

    id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), primary_key=True, default=uuid4
    )

    # Immutable Agent Skills name and sandbox directory name.
    name: Mapped[str] = mapped_column(String(64), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)

    # The id in BUILT_IN_SKILLS of an old built-in row. NULL on an old custom
    # row.
    built_in_skill_id: Mapped[str | None] = mapped_column(String, nullable=True)

    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    __table_args__ = (UniqueConstraint("name", "id", name="uq_skill_name_id"),)


class Marketplace(Base):
    """Where a plugin comes from: a user's "My uploads", the tenant's
    Organization library, or a GitHub repository (personal with an owner,
    company without). A marketplace grants no access."""

    __tablename__ = "plugin_marketplace"

    id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), primary_key=True, default=uuid4
    )
    kind: Mapped[MarketplaceKind] = mapped_column(
        Enum(
            MarketplaceKind,
            native_enum=False,
            values_callable=lambda x: [e.value for e in x],
        ),
        nullable=False,
    )
    name: Mapped[str] = mapped_column(String, nullable=False)
    owner_user_id: Mapped[UUID | None] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("user.id", ondelete="CASCADE"),
        nullable=True,
    )
    # A plugin with no installation_policy follows this value.
    default_installation_policy: Mapped[PluginInstallationPolicy] = mapped_column(
        Enum(PluginInstallationPolicy, native_enum=False),
        nullable=False,
        default=PluginInstallationPolicy.AVAILABLE,
        server_default=PluginInstallationPolicy.AVAILABLE.value,
    )
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    # GitHub source: owner/repo, plus '' for no folder or ref.
    repository: Mapped[str | None] = mapped_column(String, nullable=True)
    folder: Mapped[str] = mapped_column(String, nullable=False, server_default="")
    ref: Mapped[str] = mapped_column(String, nullable=False, server_default="")
    login_user_id: Mapped[UUID | None] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey(
            "user.id", ondelete="SET NULL", name="fk_plugin_marketplace_login_user"
        ),
        nullable=True,
    )
    last_synced_revision: Mapped[str | None] = mapped_column(String(40), nullable=True)
    last_synced_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_sync_result: Mapped[list[dict[str, Any]] | None] = mapped_column(
        PGJSONB(), nullable=True
    )
    # The GitHub push webhook that starts a sync. Null: no sync on push.
    webhook_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    webhook_secret: Mapped[SensitiveValue[str] | None] = mapped_column(
        EncryptedString(), nullable=True
    )
    # The login that last saved the webhook. A later login may not be a
    # repository admin, and then only this one can delete the webhook.
    webhook_user_id: Mapped[UUID | None] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey(
            "user.id", ondelete="SET NULL", name="fk_plugin_marketplace_webhook_user"
        ),
        nullable=True,
    )
    webhook_created_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # The first signed delivery. Null: GitHub has not reached Onyx yet.
    webhook_reached_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # The newest push that no finished sync has read. The timed check retries it.
    webhook_pushed_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    __table_args__ = (
        CheckConstraint(
            "(kind = 'user_uploads' AND owner_user_id IS NOT NULL) "
            "OR (kind = 'organization_library' AND owner_user_id IS NULL) "
            "OR (kind = 'github' AND repository IS NOT NULL)",
            name="ck_plugin_marketplace_owner_by_kind",
        ),
        Index(
            "uq_plugin_marketplace_personal_source",
            "owner_user_id",
            "repository",
            "folder",
            "ref",
            unique=True,
            postgresql_where=text("kind = 'github' AND owner_user_id IS NOT NULL"),
        ),
        Index(
            "uq_plugin_marketplace_company_source",
            "repository",
            "folder",
            "ref",
            unique=True,
            postgresql_where=text("kind = 'github' AND owner_user_id IS NULL"),
        ),
        Index(
            "uq_plugin_marketplace_organization_library",
            "kind",
            unique=True,
            postgresql_where=text("kind = 'organization_library'"),
        ),
        Index(
            "uq_plugin_marketplace_user_uploads_owner",
            "owner_user_id",
            unique=True,
            postgresql_where=text("kind = 'user_uploads'"),
        ),
    )


class Plugin(Base):
    """The package with identity: name, access and install settings. A custom
    skill is a plugin whose legacy skill row has the same id. Kind (skill or
    plugin) is not stored: it comes from the layout of each version.

    Published means: in the Organization library. published_version_id is only
    the version the organization runs; NULL means current_version_id."""

    __tablename__ = "plugin"

    id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), primary_key=True, default=uuid4
    )
    # Label in the marketplace. A plugin_skill frontmatter name can differ.
    name: Mapped[str] = mapped_column(String(64), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    marketplace_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("plugin_marketplace.id", ondelete="RESTRICT"),
        nullable=False,
    )
    author_user_id: Mapped[UUID | None] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("user.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    # NULL means: use the marketplace default and follow later changes to it.
    installation_policy: Mapped[PluginInstallationPolicy | None] = mapped_column(
        Enum(PluginInstallationPolicy, native_enum=False),
        nullable=True,
    )
    current_version_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), nullable=False
    )
    published_version_id: Mapped[UUID | None] = mapped_column(
        PGUUID(as_uuid=True), nullable=True
    )
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    marketplace: Mapped[Marketplace] = relationship("Marketplace")

    __table_args__ = (
        UniqueConstraint("marketplace_id", "name", name="uq_plugin_marketplace_name"),
        CheckConstraint(
            "published_version_id IS NOT NULL OR author_user_id IS NOT NULL",
            name="ck_private_plugin_has_owner",
        ),
    )


class PluginVersion(Base):
    """One immutable copy of a plugin's files."""

    __tablename__ = "plugin_version"

    id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), primary_key=True, default=uuid4
    )
    plugin_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("plugin.id", ondelete="CASCADE"),
        nullable=False,
    )
    version_number: Mapped[int] = mapped_column(Integer, nullable=False)
    # NULL after pruning.
    bundle_file_id: Mapped[str | None] = mapped_column(String, nullable=True)
    bundle_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    is_valid: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    # One {path, size, sha256} entry per file. NULL for a version copied from
    # a legacy skill row.
    file_manifest: Mapped[list[dict[str, Any]] | None] = mapped_column(
        PGJSONB(), nullable=True, deferred=True
    )
    unpacked_size_bytes: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    file_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    manifest: Mapped[dict[str, Any] | None] = mapped_column(PGJSONB(), nullable=True)
    needs: Mapped[list[dict[str, Any]] | None] = mapped_column(PGJSONB(), nullable=True)
    # The entries of the plugin's hook config (onyx.skills.plugin_hooks), Onyx
    # runs them or not. NULL for a version stored before hooks were read.
    hooks: Mapped[list[dict[str, Any]] | None] = mapped_column(PGJSONB(), nullable=True)
    created_by_user_id: Mapped[UUID | None] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("user.id", ondelete="SET NULL"),
        nullable=True,
    )
    # Snapshot, so authorship survives a user delete.
    created_by_email: Mapped[str | None] = mapped_column(String, nullable=True)
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    __table_args__ = (
        UniqueConstraint(
            "plugin_id", "version_number", name="uq_plugin_version_plugin_number"
        ),
        # Target of the plugin's composite version pointers.
        UniqueConstraint("id", "plugin_id", name="uq_plugin_version_id_plugin"),
    )


class PluginReviewRequest(Base):
    """One request to publish a plugin version to the organization, and the
    admin's decision, or a publish without review (PUBLISHED). A plugin has
    at most one pending request. The newest row of a plugin is its review
    state."""

    __tablename__ = "plugin_review_request"

    id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), primary_key=True, default=uuid4
    )
    plugin_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("plugin.id", ondelete="CASCADE"),
        nullable=False,
    )
    version_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    status: Mapped[PluginReviewStatus] = mapped_column(
        Enum(PluginReviewStatus, native_enum=False), nullable=False
    )
    requested_by_user_id: Mapped[UUID | None] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("user.id", ondelete="SET NULL"),
        nullable=True,
    )
    # The time of the insert, not of the transaction start, so the newest
    # request of a plugin is the last one written.
    requested_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.clock_timestamp(), nullable=False
    )
    # Set when the request stops being pending. decided_by_user_id is the
    # admin who approved or denied it.
    decided_by_user_id: Mapped[UUID | None] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("user.id", ondelete="SET NULL"),
        nullable=True,
    )
    decided_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # The admin's optional reason for a denial.
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)

    __table_args__ = (
        ForeignKeyConstraint(
            ["version_id", "plugin_id"],
            ["plugin_version.id", "plugin_version.plugin_id"],
            ondelete="CASCADE",
            name="fk_plugin_review_request_version",
        ),
        Index(
            "uq_plugin_review_request_pending",
            "plugin_id",
            unique=True,
            postgresql_where=text("status = 'PENDING'"),
        ),
        Index(
            "ix_plugin_review_request_plugin_requested_at",
            "plugin_id",
            "requested_at",
        ),
    )


class PluginUsage(Base):
    """One day on which a user used a plugin in chat: a message picked one of
    its skills, or the agent loaded one. A row for each day keeps the table
    small and still counts the users of a period."""

    __tablename__ = "plugin_usage"

    plugin_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("plugin.id", ondelete="CASCADE"),
        primary_key=True,
    )
    user_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("user.id", ondelete="CASCADE"),
        primary_key=True,
    )
    used_on: Mapped[datetime.date] = mapped_column(Date, primary_key=True)

    __table_args__ = (Index("ix_plugin_usage_used_on", "used_on"),)


class PluginSkill(Base):
    """One skill in one plugin version."""

    __tablename__ = "plugin_skill"

    id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), primary_key=True, default=uuid4
    )
    plugin_version_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("plugin_version.id", ondelete="CASCADE"),
        nullable=False,
    )
    # Folder in the bundle; empty for a SKILL.md at the root.
    path: Mapped[str] = mapped_column(String, nullable=False, server_default="")
    # Raw SKILL.md, the source of truth. NULL when larger than 256 KiB or not yet
    # repaired; readers then open the bundle.
    skill_md: Mapped[str | None] = mapped_column(Text, nullable=True, deferred=True)
    # Parsed copy of the SKILL.md frontmatter. Always holds a string name, the
    # skill name, and a description.
    frontmatter: Mapped[dict[str, Any]] = mapped_column(PGJSONB(), nullable=False)

    __table_args__ = (
        CheckConstraint(
            "coalesce(jsonb_typeof(frontmatter -> 'name'), '') = 'string'",
            name="ck_plugin_skill_frontmatter_name",
        ),
        Index(
            "uq_plugin_skill_version_name",
            "plugin_version_id",
            text("(frontmatter ->> 'name')"),
            unique=True,
        ),
    )


class Plugin__User(Base):
    __tablename__ = "plugin__user"

    plugin_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("plugin.id", ondelete="CASCADE"),
        primary_key=True,
    )
    user_id: Mapped[UUID] = mapped_column(
        ForeignKey("user.id", ondelete="CASCADE"),
        primary_key=True,
    )
    permission: Mapped[SkillSharePermission] = mapped_column(
        Enum(SkillSharePermission, native_enum=False),
        nullable=False,
        default=SkillSharePermission.VIEWER,
        server_default=SkillSharePermission.VIEWER.value,
    )
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    __table_args__ = (Index("ix_plugin__user_user_id", "user_id"),)


class Plugin__UserGroup(Base):
    __tablename__ = "plugin__user_group"

    plugin_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("plugin.id", ondelete="CASCADE"),
        primary_key=True,
    )
    user_group_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("user_group.id", ondelete="CASCADE"),
        primary_key=True,
    )
    # NULL: the row holds only a group install setting and grants no access.
    permission: Mapped[SkillSharePermission | None] = mapped_column(
        Enum(SkillSharePermission, native_enum=False),
        nullable=True,
    )
    # NULL: no group override.
    installation_policy: Mapped[PluginInstallationPolicy | None] = mapped_column(
        Enum(PluginInstallationPolicy, native_enum=False),
        nullable=True,
    )
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    __table_args__ = (Index("ix_plugin__user_group_user_group_id", "user_group_id"),)


class UserPluginPreference(Base):
    __tablename__ = "user_plugin_preference"

    user_id: Mapped[UUID] = mapped_column(
        ForeignKey("user.id", ondelete="CASCADE"), primary_key=True
    )
    plugin_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("plugin.id", ondelete="CASCADE"),
        primary_key=True,
    )
    enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )
    # Last time the user turned the plugin on. NULL for backfilled rows.
    enabled_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    __table_args__ = (Index("ix_user_plugin_preference_plugin_id", "plugin_id"),)


class Integration(Base):
    """A connection from Onyx to one service: an MCP server or an HTTP API. It
    stands alone and owns its access: the install setting of the company and
    of groups (``integration__user_group``), the admin grants to users
    (``integration__user``) and the on/off choice of each user
    (``user_integration_preference``). It is for the organization: an
    action manager adds it and gives it to people. A plugin gives no
    access to it. The settings of each kind stay on the kind's own table
    (``mcp_server``, ``api_app``, or the OpenAPI ``tool`` row).

    Read a kind table only for the settings of its kind: the server URL and
    transport, the spec. Its name, owner, access,
    sign-in and approval columns are old copies. This table, its access
    tables, ``integration_oauth_client``, ``integration_connection`` and
    ``integration_action_policy`` own those."""

    __tablename__ = "integration"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    kind: Mapped[IntegrationKind] = mapped_column(
        Enum(
            IntegrationKind,
            native_enum=False,
            values_callable=lambda x: [e.value for e in x],
        ),
        nullable=False,
    )
    name: Mapped[str] = mapped_column(String, nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    # The creator, for display and for the integrations that a scoped
    # manager manages. The creator always has access (db/integration_access.py)
    # but no right to manage. NULL when not known, or when the
    # creator was deleted. The person who signs in is
    # ``IntegrationConnection.user_id``.
    owner_user_id: Mapped[UUID | None] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("user.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    # The company install setting. NOT_AVAILABLE (Off): only the groups with
    # their own setting above it and the granted users have access.
    installation_policy: Mapped[PluginInstallationPolicy] = mapped_column(
        Enum(PluginInstallationPolicy, native_enum=False),
        nullable=False,
        default=PluginInstallationPolicy.NOT_AVAILABLE,
        server_default=PluginInstallationPolicy.NOT_AVAILABLE.value,
    )
    auth_mode: Mapped[IntegrationAuthMode] = mapped_column(
        Enum(
            IntegrationAuthMode,
            native_enum=False,
            values_callable=lambda x: [e.value for e in x],
        ),
        nullable=False,
    )
    auth_method: Mapped[IntegrationAuthMethod | None] = mapped_column(
        Enum(
            IntegrationAuthMethod,
            native_enum=False,
            values_callable=lambda x: [e.value for e in x],
        ),
        nullable=True,
    )
    # The fields a person fills for an api_key connection.
    credential_fields: Mapped[list[dict[str, Any]] | None] = mapped_column(
        PGJSONB(), nullable=True
    )
    # How a credential goes on a request, e.g. {"Authorization": "Bearer {api_key}"}.
    header_template: Mapped[dict[str, str] | None] = mapped_column(
        PGJSONB(), nullable=True
    )
    users_can_save_always_allow: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )
    extra_server_urls: Mapped[list[str]] = mapped_column(
        postgresql.ARRAY(String), nullable=False, default=list, server_default="{}"
    )
    # The API row of its kind that holds the settings. Deleting that row
    # deletes the integration. The settings of an MCP integration are its
    # mcp_server rows, which point at it.
    tool_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("tool.id", ondelete="CASCADE"), nullable=True, unique=True
    )
    # The definition of a custom REST or GraphQL app. For one release an
    # OpenAPI integration also keeps its tool_id, and both rows are written.
    api_app_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("api_app.id", name="fk_integration_api_app"), nullable=True
    )
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    actions: Mapped[list["IntegrationAction"]] = relationship(
        "IntegrationAction",
        back_populates="integration",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )
    oauth_client: Mapped["IntegrationOAuthClient | None"] = relationship(
        "IntegrationOAuthClient",
        back_populates="integration",
        cascade="all, delete-orphan",
        passive_deletes=True,
        uselist=False,
    )

    __table_args__ = (
        # The value checks of the integration tables: SQL migrations write
        # these columns as plain strings, past the enum type. A value outside
        # the enum makes each ORM read of the row raise.
        # Old code still writes the kind tables, so the database keeps each
        # integration tied to exactly one row of its kind. For one release a
        # REST app has both tool_id and api_app_id; a GraphQL app has only
        # api_app_id.
        CheckConstraint(
            "CASE WHEN kind = 'mcp' "
            "THEN num_nonnulls(tool_id, api_app_id) = 0 "
            "ELSE coalesce(tool_id, api_app_id) IS NOT NULL "
            "END",
            name="ck_integration_kind_row",
        ),
        CheckConstraint("kind IN ('mcp', 'api')", name="ck_integration_kind"),
        CheckConstraint(
            "auth_mode IN ('none', 'shared', 'individual')",
            name="ck_integration_auth_mode",
        ),
        CheckConstraint(
            "auth_method IN "
            "('oauth2', 'api_key', 'onyx_login', 'managed', 'client_credentials')",
            name="ck_integration_auth_method",
        ),
        Index("ix_integration_api_app_id", "api_app_id", unique=True),
    )


class ApiApp(Base):
    """The definition of a custom app that Onyx calls for the user: a REST API
    from an OpenAPI document, or a GraphQL API from a schema. Its integration
    points at it through ``Integration.api_app_id``."""

    __tablename__ = "api_app"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    api_type: Mapped[ApiAppType] = mapped_column(
        Enum(
            ApiAppType,
            native_enum=False,
            values_callable=lambda x: [e.value for e in x],
        ),
        nullable=False,
    )
    base_url: Mapped[str] = mapped_column(Text, nullable=False)
    # The spec as uploaded, JSON or YAML text.
    openapi_document: Mapped[str | None] = mapped_column(Text, nullable=True)
    # The schema as SDL.
    graphql_schema: Mapped[str | None] = mapped_column(Text, nullable=True)

    __table_args__ = (
        # Two writers fill these columns outside the app's validation: the SQL
        # copy in revision c2caf6a8285c, and for one release the dual write
        # beside the OpenAPI tool row.
        CheckConstraint(
            "(api_type = 'rest' AND openapi_document IS NOT NULL "
            "AND graphql_schema IS NULL) "
            "OR (api_type = 'graphql' AND graphql_schema IS NOT NULL "
            "AND openapi_document IS NULL)",
            name="ck_api_app_definition",
        ),
    )


class IntegrationAction(Base):
    """One action of an integration: an MCP tool, an OpenAPI operation, a
    GraphQL root field, or an entry of a built-in provider catalog. Every
    reference (policies, agent and task settings, approvals, chat tool
    options) points at ``id``. A sync keeps the row of a tool that it lists
    again, so the id lasts as long as the tool."""

    __tablename__ = "integration_action"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    integration_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("integration.id", ondelete="CASCADE"), nullable=False
    )
    # The MCP tool name, the OpenAPI operationId, ``query.<field>`` or
    # ``mutation.<field>``, or the provider action id.
    key: Mapped[str] = mapped_column(String, nullable=False)
    source: Mapped[IntegrationActionSource] = mapped_column(
        Enum(
            IntegrationActionSource,
            native_enum=False,
            values_callable=lambda x: [e.value for e in x],
        ),
        nullable=False,
    )
    display_name: Mapped[str] = mapped_column(String, nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    read_only: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    # The value the catalog or spec starts the action at. An admin policy row
    # overrides it.
    default_policy: Mapped[IntegrationActionPolicyValue | None] = mapped_column(
        Enum(
            IntegrationActionPolicyValue,
            native_enum=False,
            values_callable=lambda x: [e.value for e in x],
        ),
        nullable=True,
    )
    # Set: chat can offer the action as an LLM tool.
    input_schema: Mapped[dict[str, Any] | None] = mapped_column(
        PGJSONB(), nullable=True
    )
    output_schema: Mapped[dict[str, Any] | None] = mapped_column(
        PGJSONB(), nullable=True
    )
    # OpenAPI only: the egress proxy matches a request on these.
    http_method: Mapped[str | None] = mapped_column(String, nullable=True)
    path_template: Mapped[str | None] = mapped_column(String, nullable=True)
    # False: no listing has confirmed the tool since its server changed or
    # stopped answering. Chat does not offer it; its references stay.
    available: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    integration: Mapped["Integration"] = relationship(
        "Integration", back_populates="actions"
    )
    # The MCP server of the tool, for an action of an MCP integration.
    mcp_server_id: Mapped[int | None] = mapped_column(
        Integer,
        ForeignKey(
            "mcp_server.id",
            ondelete="CASCADE",
            name="fk_integration_action_mcp_server",
        ),
        nullable=True,
        index=True,
    )

    __table_args__ = (
        # An MCP tool is unique on its server, so two servers of an
        # integration can have a tool of one name.
        Index(
            "uq_integration_action_integration_key",
            "integration_id",
            text("COALESCE(mcp_server_id, 0)"),
            "key",
            unique=True,
        ),
        CheckConstraint(
            "source IN ('mcp', 'openapi', 'external_app', 'graphql')",
            name="ck_integration_action_source",
        ),
        CheckConstraint(
            "default_policy IN ('allow', 'auto', 'ask', 'blocked')",
            name="ck_integration_action_default_policy",
        ),
    )


class IntegrationOAuthClient(Base):
    """The OAuth client of an integration with ``auth_method = oauth2``."""

    __tablename__ = "integration_oauth_client"

    integration_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("integration.id", ondelete="CASCADE"), primary_key=True
    )
    provider_mode: Mapped[IntegrationOAuthProviderMode] = mapped_column(
        Enum(
            IntegrationOAuthProviderMode,
            native_enum=False,
            values_callable=lambda x: [e.value for e in x],
        ),
        nullable=False,
    )
    # NULL for discovery and onyx: discovery or the catalog entry gives the
    # endpoints.
    authorization_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    token_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    # NULL: the provider or discovery default.
    scopes: Mapped[list[str] | None] = mapped_column(
        postgresql.ARRAY(String), nullable=True
    )
    additional_params: Mapped[dict[str, str] | None] = mapped_column(
        PGJSONB(), nullable=True
    )
    # NULL: the provider or the MCP client decides.
    pkce: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    # For a client that an admin entered. NULL: automatic, from the methods
    # that the authorization server lists.
    token_endpoint_auth_method: Mapped[OAuthTokenEndpointAuthMethod | None] = (
        mapped_column(
            Enum(
                OAuthTokenEndpointAuthMethod,
                native_enum=False,
                values_callable=lambda x: [e.value for e in x],
            ),
            nullable=True,
        )
    )
    cimd_enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    client_id: Mapped[SensitiveValue[str] | None] = mapped_column(
        EncryptedString(), nullable=True
    )
    client_secret: Mapped[SensitiveValue[str] | None] = mapped_column(
        EncryptedString(), nullable=True
    )
    # Dynamic client registration: registration_access_token and
    # registration_client_uri.
    registration: Mapped[SensitiveValue[dict[str, Any]] | None] = mapped_column(
        EncryptedJson(), nullable=True
    )
    # The old format of a secret that the migration copied as it was, such as
    # mcp_config. Read it with the old shape; a write saves the new format and
    # clears it. NULL: the new format.
    legacy_format: Mapped[str | None] = mapped_column(String, nullable=True)
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    integration: Mapped["Integration"] = relationship(
        "Integration", back_populates="oauth_client"
    )

    __table_args__ = (
        CheckConstraint(
            "provider_mode IN ('manual', 'discovery', 'onyx')",
            name="ck_integration_oauth_client_provider_mode",
        ),
    )


class IntegrationConnection(Base):
    """One credential on one integration, for one user or (no user_id) for
    the organization."""

    __tablename__ = "integration_connection"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    integration_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("integration.id", ondelete="CASCADE"), nullable=False
    )
    user_id: Mapped[UUID | None] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("user.id", ondelete="CASCADE"),
        nullable=True,
    )
    secret: Mapped[SensitiveValue[dict[str, Any]]] = mapped_column(
        EncryptedJson(), nullable=False
    )
    expires_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    granted_scopes: Mapped[list[str] | None] = mapped_column(
        postgresql.ARRAY(String), nullable=True
    )
    status: Mapped[IntegrationConnectionStatus] = mapped_column(
        Enum(
            IntegrationConnectionStatus,
            native_enum=False,
            values_callable=lambda x: [e.value for e in x],
        ),
        nullable=False,
        default=IntegrationConnectionStatus.CONNECTED,
        server_default=IntegrationConnectionStatus.CONNECTED.value,
    )
    status_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    # The old format of a secret that the migration copied as it was, such as
    # mcp_config. Read it with the old shape; a write saves the new format and
    # clears it. NULL: the new format.
    legacy_format: Mapped[str | None] = mapped_column(String, nullable=True)
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    __table_args__ = (
        CheckConstraint(
            "status IN ('connected', 'needs_reconnect')",
            name="ck_integration_connection_status",
        ),
        Index("ix_integration_connection_integration_id", "integration_id"),
        Index(
            "uq_integration_connection_organization",
            "integration_id",
            unique=True,
            postgresql_where=text("user_id IS NULL"),
        ),
        Index(
            "uq_integration_connection_user",
            "user_id",
            "integration_id",
            unique=True,
            postgresql_where=text("user_id IS NOT NULL"),
        ),
    )


class Integration__User(Base):
    """An admin grant of an integration to one user, who gets it as
    Available."""

    __tablename__ = "integration__user"

    integration_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("integration.id", ondelete="CASCADE"), primary_key=True
    )
    user_id: Mapped[UUID] = mapped_column(
        ForeignKey("user.id", ondelete="CASCADE"), primary_key=True
    )
    # Only VIEWER is written.
    permission: Mapped[SkillSharePermission] = mapped_column(
        Enum(SkillSharePermission, native_enum=False),
        nullable=False,
        default=SkillSharePermission.VIEWER,
        server_default=SkillSharePermission.VIEWER.value,
    )
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    __table_args__ = (Index("ix_integration__user_user_id", "user_id"),)


class Integration__UserGroup(Base):
    __tablename__ = "integration__user_group"

    integration_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("integration.id", ondelete="CASCADE"), primary_key=True
    )
    user_group_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("user_group.id", ondelete="CASCADE"),
        primary_key=True,
    )
    # The group's own install setting of the integration.
    installation_policy: Mapped[PluginInstallationPolicy] = mapped_column(
        Enum(PluginInstallationPolicy, native_enum=False),
        nullable=False,
    )
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    __table_args__ = (
        Index("ix_integration__user_group_user_group_id", "user_group_id"),
    )


class UserIntegrationPreference(Base):
    __tablename__ = "user_integration_preference"

    user_id: Mapped[UUID] = mapped_column(
        ForeignKey("user.id", ondelete="CASCADE"), primary_key=True
    )
    integration_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("integration.id", ondelete="CASCADE"), primary_key=True
    )
    enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )
    # Last time the user turned the integration on. NULL for copied rows.
    enabled_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    __table_args__ = (
        Index("ix_user_integration_preference_integration_id", "integration_id"),
    )


class IntegrationActionPolicy(Base):
    """The admin value (no user_id and no user_group_id), the value for one
    group, or the saved choice of one user for one action. The row with no
    action is the default for each action with no row of its own."""

    __tablename__ = "integration_action_policy"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    integration_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("integration.id", ondelete="CASCADE"), nullable=False
    )
    # NULL: the default row of the integration.
    action_id: Mapped[int | None] = mapped_column(
        Integer,
        ForeignKey(
            "integration_action.id",
            ondelete="CASCADE",
            name="fk_integration_action_policy_action_id",
        ),
        nullable=True,
    )
    user_id: Mapped[UUID | None] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("user.id", ondelete="CASCADE"),
        nullable=True,
    )
    # No code reads or writes a group row yet.
    user_group_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("user_group.id", ondelete="CASCADE"), nullable=True
    )
    policy: Mapped[IntegrationActionPolicyValue] = mapped_column(
        Enum(
            IntegrationActionPolicyValue,
            native_enum=False,
            values_callable=lambda x: [e.value for e in x],
        ),
        nullable=False,
    )
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    __table_args__ = (
        CheckConstraint(
            "policy IN ('allow', 'auto', 'ask', 'blocked')",
            name="ck_integration_action_policy_policy",
        ),
        # Each unique index covers one scope. A row with a user and a group
        # would be in two, and a writer of one scope cannot see the other.
        CheckConstraint(
            "num_nonnulls(user_id, user_group_id) <= 1",
            name="ck_integration_action_policy_single_scope",
        ),
        Index("ix_integration_action_policy_integration_id", "integration_id"),
        Index("ix_integration_action_policy_action_id", "action_id"),
        # COALESCE: Postgres before 15 has no NULLS NOT DISTINCT, and the
        # default row has no action.
        Index(
            "uq_integration_action_policy_admin",
            "integration_id",
            text("COALESCE(action_id, 0)"),
            unique=True,
            postgresql_where=text("user_id IS NULL AND user_group_id IS NULL"),
        ),
        Index(
            "uq_integration_action_policy_user_group",
            "user_group_id",
            "integration_id",
            text("COALESCE(action_id, 0)"),
            unique=True,
            postgresql_where=text("user_group_id IS NOT NULL"),
        ),
        Index(
            "uq_integration_action_policy_user",
            "user_id",
            "integration_id",
            text("COALESCE(action_id, 0)"),
            unique=True,
            postgresql_where=text("user_id IS NOT NULL"),
        ),
    )


class Persona__Integration(Base):
    """An integration on an agent. The link gives no access: each user of
    the agent needs access to the integration."""

    __tablename__ = "persona__integration"

    persona_id: Mapped[int] = mapped_column(
        ForeignKey("persona.id", ondelete="CASCADE"), primary_key=True
    )
    integration_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("integration.id", ondelete="CASCADE"), primary_key=True
    )
    # The setting of each action that has no row in persona__integration_action.
    default_policy: Mapped[LinkValue] = mapped_column(
        Enum(
            LinkValue,
            native_enum=False,
            values_callable=lambda x: [e.value for e in x],
        ),
        nullable=False,
        default=LinkValue.INHERIT,
        server_default=LinkValue.INHERIT.value,
    )

    __table_args__ = (
        Index("ix_persona__integration_integration_id", "integration_id"),
        CheckConstraint(
            "default_policy IN ('inherit', 'allow', 'auto', 'ask', 'blocked')",
            name="ck_persona__integration_default_policy",
        ),
    )


class Persona__IntegrationAction(Base):
    """The setting of one action on an agent link. A row exists only for an action with a setting or argument
    overrides; each other action takes the link's ``default_policy``.
    Removing the integration from the link, or deleting the action, deletes
    the row."""

    __tablename__ = "persona__integration_action"

    persona_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    integration_action_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("integration_action.id", ondelete="CASCADE"),
        primary_key=True,
    )
    integration_id: Mapped[int] = mapped_column(Integer, nullable=False)
    # NULL: the row holds only argument overrides, and the action takes the
    # link's default. Inherit is an explicit choice of the integration's
    # value over a stricter or looser link default.
    policy: Mapped[LinkValue | None] = mapped_column(
        Enum(
            LinkValue,
            native_enum=False,
            values_callable=lambda x: [e.value for e in x],
        ),
        nullable=True,
    )
    # Argument name to value template (onyx/tools/argument_overrides.py). The
    # model does not see these arguments.
    argument_overrides: Mapped[dict[str, str]] = mapped_column(
        PGJSONB(), nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["persona_id", "integration_id"],
            ["persona__integration.persona_id", "persona__integration.integration_id"],
            ondelete="CASCADE",
            name="fk_persona__integration_action_link",
        ),
        Index(
            "ix_persona__integration_action_integration_action_id",
            "integration_action_id",
        ),
        CheckConstraint(
            "policy IN ('inherit', 'allow', 'auto', 'ask', 'blocked')",
            name="ck_persona__integration_action_policy",
        ),
    )


class ScheduledTask__RemovedIntegration(Base):
    """No foreign key: the integration delete must not lock the task row, or
    it can deadlock with a task save."""

    __tablename__ = "scheduled_task__removed_integration"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    scheduled_task_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), nullable=False, index=True
    )
    integration_name: Mapped[str] = mapped_column(String, nullable=False)
    removed_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class ScheduledTask__Integration(Base):
    """An integration on a task."""

    __tablename__ = "scheduled_task__integration"

    scheduled_task_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("scheduled_task.id", ondelete="CASCADE"),
        primary_key=True,
    )
    integration_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("integration.id", ondelete="CASCADE"), primary_key=True
    )
    # The setting of each action that has no row in scheduled_task__integration_action.
    default_policy: Mapped[LinkValue] = mapped_column(
        Enum(
            LinkValue,
            native_enum=False,
            values_callable=lambda x: [e.value for e in x],
        ),
        nullable=False,
        default=LinkValue.INHERIT,
        server_default=LinkValue.INHERIT.value,
    )

    __table_args__ = (
        Index("ix_scheduled_task__integration_integration_id", "integration_id"),
        CheckConstraint(
            "default_policy IN ('inherit', 'allow', 'auto', 'ask', 'blocked')",
            name="ck_scheduled_task__integration_default_policy",
        ),
    )


class ScheduledTask__IntegrationAction(Base):
    """The setting of one action on a task link. A row exists only for an action with a setting or argument
    overrides; each other action takes the link's ``default_policy``.
    Removing the integration from the link, or deleting the action, deletes
    the row."""

    __tablename__ = "scheduled_task__integration_action"

    scheduled_task_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), primary_key=True
    )
    integration_action_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("integration_action.id", ondelete="CASCADE"),
        primary_key=True,
    )
    integration_id: Mapped[int] = mapped_column(Integer, nullable=False)
    # NULL: the row holds only argument overrides, and the action takes the
    # link's default. Inherit is an explicit choice of the integration's
    # value over a stricter or looser link default.
    policy: Mapped[LinkValue | None] = mapped_column(
        Enum(
            LinkValue,
            native_enum=False,
            values_callable=lambda x: [e.value for e in x],
        ),
        nullable=True,
    )
    # Argument name to value template (onyx/tools/argument_overrides.py). The
    # model does not see these arguments.
    argument_overrides: Mapped[dict[str, str]] = mapped_column(
        PGJSONB(), nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["scheduled_task_id", "integration_id"],
            [
                "scheduled_task__integration.scheduled_task_id",
                "scheduled_task__integration.integration_id",
            ],
            ondelete="CASCADE",
            name="fk_scheduled_task__integration_action_link",
        ),
        Index(
            "ix_scheduled_task__integration_action_integration_action_id",
            "integration_action_id",
        ),
        CheckConstraint(
            "policy IN ('inherit', 'allow', 'auto', 'ask', 'blocked')",
            name="ck_scheduled_task__integration_action_policy",
        ),
    )


"""
************************************************************************
Enterprise Edition Models
************************************************************************

These models are only used in Enterprise Edition only features in Onyx.
They are kept here to simplify the codebase and avoid having different assumptions
on the shape of data being passed around between the MIT and EE versions of Onyx.

In the MIT version of Onyx, assume these tables are always empty.
"""


class SamlAccount(Base):
    __tablename__ = "saml"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("user.id", ondelete="CASCADE"), unique=True
    )
    encrypted_cookie: Mapped[str] = mapped_column(Text, unique=True)
    expires_at: Mapped[datetime.datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    user: Mapped[User] = relationship("User")


class UserGroup__ConnectorCredentialPair(Base):
    __tablename__ = "user_group__connector_credential_pair"

    user_group_id: Mapped[int] = mapped_column(
        ForeignKey("user_group.id"), primary_key=True
    )
    cc_pair_id: Mapped[int] = mapped_column(
        ForeignKey("connector_credential_pair.id"), primary_key=True
    )
    # if `True`, then is part of the current state of the UserGroup
    # if `False`, then is a part of the prior state of the UserGroup
    # rows with `is_current=False` should be deleted when the UserGroup
    # is updated and should not exist for a given UserGroup if
    # `UserGroup.is_up_to_date == True`
    is_current: Mapped[bool] = mapped_column(
        Boolean,
        default=True,
        primary_key=True,
    )
    role: Mapped[ConnectorManageRole] = mapped_column(
        Enum(ConnectorManageRole, native_enum=False), nullable=False
    )

    cc_pair: Mapped[ConnectorCredentialPair] = relationship(
        "ConnectorCredentialPair",
    )


class UserGroup__CCPairDataAccess(Base):
    """Data-access groups of a cc-pair: groups whose members may read its
    documents. For a PRIVATE pair, members see every document. For a
    SYNC_RESTRICTED pair, members see only what the source's own permissions
    allow. Separate from UserGroup__ConnectorCredentialPair, which scopes who
    may manage the pair."""

    __tablename__ = "user_group__cc_pair_data_access"
    # A row copies its pair's access type, and the foreign key matches both, so
    # a row can exist only while its pair takes groups. Moving a pair to a type
    # without groups fails until its rows are removed; PRIVATE <-> SYNC_RESTRICTED
    # cascades.
    __table_args__ = (
        ForeignKeyConstraint(
            ["cc_pair_id", "access_type"],
            ["connector_credential_pair.id", "connector_credential_pair.access_type"],
            ondelete="CASCADE",
            onupdate="CASCADE",
            name="fk_cc_pair_data_access_cc_pair_access_type",
        ),
        CheckConstraint(
            "access_type IN ('PRIVATE', 'SYNC_RESTRICTED')",
            name="ck_cc_pair_data_access_group_access_type",
        ),
    )

    cc_pair_id: Mapped[int] = mapped_column(primary_key=True)
    user_group_id: Mapped[int] = mapped_column(
        ForeignKey("user_group.id", ondelete="CASCADE"),
        primary_key=True,
        index=True,
    )
    access_type: Mapped[AccessType] = mapped_column(
        Enum(AccessType, native_enum=False), nullable=False
    )


class Connector__ConnectGroup(Base):
    """Groups whose members may connect a personal index template. This grants
    no read access: each user reads only the documents of their own pair."""

    __tablename__ = "connector__connect_group"

    connector_id: Mapped[int] = mapped_column(
        ForeignKey("connector.id", ondelete="CASCADE"), primary_key=True
    )
    user_group_id: Mapped[int] = mapped_column(
        ForeignKey("user_group.id", ondelete="CASCADE"),
        primary_key=True,
        index=True,
    )


class Persona__UserGroup(Base):
    __tablename__ = "persona__user_group"

    persona_id: Mapped[int] = mapped_column(ForeignKey("persona.id"), primary_key=True)
    user_group_id: Mapped[int] = mapped_column(
        ForeignKey("user_group.id"), primary_key=True
    )
    permission: Mapped[PersonaSharePermission] = mapped_column(
        Enum(PersonaSharePermission, native_enum=False),
        nullable=False,
        default=PersonaSharePermission.VIEWER,
        server_default=PersonaSharePermission.VIEWER.value,
    )
    # NULL: the group gets the agent's organization setting.
    installation_policy: Mapped[PluginInstallationPolicy | None] = mapped_column(
        Enum(PluginInstallationPolicy, native_enum=False),
        nullable=True,
    )

    user_group: Mapped["UserGroup"] = relationship("UserGroup")


class UserPersonaPreference(Base):
    """A user's choice to add (enabled) or disable an agent, as
    ``UserPluginPreference`` holds it for a plugin."""

    __tablename__ = "user_persona_preference"

    user_id: Mapped[UUID] = mapped_column(
        ForeignKey("user.id", ondelete="CASCADE"), primary_key=True
    )
    persona_id: Mapped[int] = mapped_column(
        ForeignKey("persona.id", ondelete="CASCADE"), primary_key=True
    )
    enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )
    # Last time the user added the agent. NULL for migrated pins.
    enabled_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    __table_args__ = (Index("ix_user_persona_preference_persona_id", "persona_id"),)


class LLMProvider__Persona(Base):
    """Association table restricting LLM providers to specific personas.

    If no such rows exist for a given LLM provider, then it is accessible by all personas.
    """

    __tablename__ = "llm_provider__persona"

    llm_provider_id: Mapped[int] = mapped_column(
        ForeignKey("llm_provider.id", ondelete="CASCADE"), primary_key=True
    )
    persona_id: Mapped[int] = mapped_column(
        ForeignKey("persona.id", ondelete="CASCADE"), primary_key=True
    )


class LLMProvider__UserGroup(Base):
    __tablename__ = "llm_provider__user_group"

    llm_provider_id: Mapped[int] = mapped_column(
        ForeignKey("llm_provider.id"), primary_key=True
    )
    user_group_id: Mapped[int] = mapped_column(
        ForeignKey("user_group.id"), primary_key=True
    )


class DocumentSet__UserGroup(Base):
    __tablename__ = "document_set__user_group"

    document_set_id: Mapped[int] = mapped_column(
        ForeignKey("document_set.id", ondelete="CASCADE"), primary_key=True
    )
    user_group_id: Mapped[int] = mapped_column(
        ForeignKey("user_group.id"), primary_key=True
    )


class Credential__UserGroup(Base):
    __tablename__ = "credential__user_group"

    credential_id: Mapped[int] = mapped_column(
        ForeignKey("credential.id"), primary_key=True
    )
    user_group_id: Mapped[int] = mapped_column(
        ForeignKey("user_group.id"), primary_key=True
    )


class UserGroup(Base):
    __tablename__ = "user_group"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String, unique=True)
    # whether or not changes to the UserGroup have been propagated to the
    # document index
    is_up_to_date: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # tell the sync job to clean up the group
    is_up_for_deletion: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False
    )
    # whether this is a default group (e.g. "Basic", "Admins") that cannot be deleted
    is_default: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)

    # Members may start incognito chats when the workspace availability mode
    # is groups-only. Ignored under the other modes.
    incognito_enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False
    )

    # Last time a user updated this user group
    time_last_modified_by_user: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    users: Mapped[list[User]] = relationship(
        "User",
        secondary=User__UserGroup.__table__,
    )
    user_group_relationships: Mapped[list[User__UserGroup]] = relationship(
        "User__UserGroup",
        viewonly=True,
    )
    cc_pairs: Mapped[list[ConnectorCredentialPair]] = relationship(
        "ConnectorCredentialPair",
        secondary=UserGroup__ConnectorCredentialPair.__table__,
        viewonly=True,
    )
    cc_pair_relationships: Mapped[list[UserGroup__ConnectorCredentialPair]] = (
        relationship(
            "UserGroup__ConnectorCredentialPair",
            viewonly=True,
        )
    )
    personas: Mapped[list[Persona]] = relationship(
        "Persona",
        secondary=Persona__UserGroup.__table__,
        viewonly=True,
    )
    document_sets: Mapped[list[DocumentSet]] = relationship(
        "DocumentSet",
        secondary=DocumentSet__UserGroup.__table__,
        viewonly=True,
    )
    credentials: Mapped[list[Credential]] = relationship(
        "Credential",
        secondary=Credential__UserGroup.__table__,
    )
    # MCP servers accessible to this user group
    accessible_mcp_servers: Mapped[list["MCPServer"]] = relationship(
        "MCPServer", secondary="mcp_server__user_group", back_populates="user_groups"
    )
    permission_grants: Mapped[list["PermissionGrant"]] = relationship(
        "PermissionGrant", back_populates="group", cascade="all, delete-orphan"
    )


"""Tables related to Token Rate Limiting
NOTE: `TokenRateLimit` is partially an MIT feature (global rate limit)
"""


class TokenRateLimit__ModelConfiguration(Base):
    """A model a spending limit covers. Code that deletes models calls
    `release_models_from_limits__no_commit` first."""

    __tablename__ = "token_rate_limit__model_configuration"

    token_rate_limit_id: Mapped[int] = mapped_column(
        ForeignKey("token_rate_limit.id", ondelete="CASCADE"), primary_key=True
    )
    model_configuration_id: Mapped[int] = mapped_column(
        ForeignKey("model_configuration.id", ondelete="CASCADE"),
        primary_key=True,
        index=True,
    )


class TokenRateLimit(Base):
    """One spending limit: a budget for one period, for all models or a set of
    models that share it. At most one enabled row per (scope, group, model set,
    period, action, threshold)."""

    __tablename__ = "token_rate_limit"

    id: Mapped[int] = mapped_column(primary_key=True)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    # Null side skips its gate; at least one must be set (check constraint below).
    token_budget: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # USD cents; Numeric(18,6) exact accumulation, 6dp for sub-cent per-token deltas.
    cost_budget_cents: Mapped[float | None] = mapped_column(
        Numeric(18, 6, asdecimal=False), nullable=True
    )
    period: Mapped[TokenRateLimitPeriod] = mapped_column(
        Enum(TokenRateLimitPeriod, native_enum=False), nullable=False
    )
    scope: Mapped[TokenRateLimitScope] = mapped_column(
        Enum(TokenRateLimitScope, native_enum=False)
    )
    # Set exactly for the group scopes.
    user_group_id: Mapped[int | None] = mapped_column(
        ForeignKey("user_group.id", ondelete="CASCADE"), nullable=True
    )
    # True: the limit counts usage of every model. False: only the models in
    # `model_links`; a limit whose last model was deleted matches nothing.
    all_models: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )
    model_links: Mapped[list[TokenRateLimit__ModelConfiguration]] = relationship(
        cascade="all, delete-orphan", passive_deletes=True, lazy="selectin"
    )

    @property
    def model_ids(self) -> tuple[int, ...]:
        """Sorted ids of the covered models; empty for an all-models limit."""
        return tuple(sorted(link.model_configuration_id for link in self.model_links))

    action: Mapped[TokenRateLimitAction] = mapped_column(
        Enum(TokenRateLimitAction, native_enum=False),
        nullable=False,
        default=TokenRateLimitAction.BLOCK,
        server_default=TokenRateLimitAction.BLOCK.value,
    )
    # An ALERT_ONLY row's percentage of the BLOCK value for the same bucket, in
    # place of absolute budgets.
    threshold_percent: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Usage before this time does not count toward the limit's current period.
    usage_reset_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    __table_args__ = (
        CheckConstraint(
            "token_budget IS NOT NULL OR cost_budget_cents IS NOT NULL "
            "OR threshold_percent IS NOT NULL",
            name="ck_token_rate_limit_budget_set",
        ),
        CheckConstraint(
            "threshold_percent IS NULL OR (action = 'ALERT_ONLY' "
            "AND token_budget IS NULL AND cost_budget_cents IS NULL "
            "AND threshold_percent BETWEEN 1 AND 100)",
            name="ck_token_rate_limit_threshold",
        ),
        CheckConstraint(
            "(scope IN ('USER_GROUP', 'USER_GROUP_MEMBER')) = (user_group_id IS NOT NULL)",
            name="ck_token_rate_limit_group",
        ),
        # Model sets are kept unique under the card lock; this covers the
        # all-models rows. Nullable key columns are coalesced: Postgres before
        # 15 has no NULLS NOT DISTINCT.
        Index(
            "uq_token_rate_limit_bucket",
            "scope",
            text("COALESCE(user_group_id, 0)"),
            "period",
            "action",
            text("COALESCE(threshold_percent, 0)"),
            unique=True,
            postgresql_where=text("enabled AND all_models"),
        ),
    )


class TokenRateLimitUsageBaseline(Base):
    """A user's usage in the reset day's bucket when a limit was reset. A
    per-user limit subtracts the user's own; a pool subtracts the sum over the
    users it covers now, so a member who leaves takes their share along.
    `user_id` None: usage with no user (system usage, or a deleted user's),
    which only the workspace pool counts."""

    __tablename__ = "token_rate_limit_usage_baseline"
    __table_args__ = (
        Index(
            "ix_token_rate_limit_usage_baseline_limit_user",
            "token_rate_limit_id",
            "user_id",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    token_rate_limit_id: Mapped[int] = mapped_column(
        ForeignKey("token_rate_limit.id", ondelete="CASCADE")
    )
    token_rate_limit: Mapped[TokenRateLimit] = relationship()
    user_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("user.id", ondelete="SET NULL"), nullable=True
    )
    tokens: Mapped[int] = mapped_column(BigInteger, nullable=False)
    cost_cents: Mapped[float] = mapped_column(
        Numeric(18, 6, asdecimal=False), nullable=False
    )


class StandardAnswerCategory(Base):
    __tablename__ = "standard_answer_category"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String, unique=True)
    standard_answers: Mapped[list["StandardAnswer"]] = relationship(
        "StandardAnswer",
        secondary=StandardAnswer__StandardAnswerCategory.__table__,
        back_populates="categories",
    )
    slack_channel_configs: Mapped[list["SlackChannelConfig"]] = relationship(
        "SlackChannelConfig",
        secondary=SlackChannelConfig__StandardAnswerCategory.__table__,
        back_populates="standard_answer_categories",
    )


class StandardAnswer(Base):
    __tablename__ = "standard_answer"

    id: Mapped[int] = mapped_column(primary_key=True)
    keyword: Mapped[str] = mapped_column(String)
    answer: Mapped[str] = mapped_column(String)
    active: Mapped[bool] = mapped_column(Boolean)
    match_regex: Mapped[bool] = mapped_column(Boolean)
    match_any_keywords: Mapped[bool] = mapped_column(Boolean)

    __table_args__ = (
        Index(
            "unique_keyword_active",
            keyword,
            active,
            unique=True,
            postgresql_where=(active == True),  # noqa: E712
        ),
    )

    categories: Mapped[list[StandardAnswerCategory]] = relationship(
        "StandardAnswerCategory",
        secondary=StandardAnswer__StandardAnswerCategory.__table__,
        back_populates="standard_answers",
    )
    chat_messages: Mapped[list[ChatMessage]] = relationship(
        "ChatMessage",
        secondary=ChatMessage__StandardAnswer.__table__,
        back_populates="standard_answers",
    )


class BackgroundError(Base):
    """Important background errors. Serves to:
    1. Ensure that important logs are kept around and not lost on rotation/container restarts
    2. A trail for high-signal events so that the debugger doesn't need to remember/know every
       possible relevant log line.
    """

    __tablename__ = "background_error"

    id: Mapped[int] = mapped_column(primary_key=True)
    message: Mapped[str] = mapped_column(String)
    time_created: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    # option to link the error to a specific CC Pair
    cc_pair_id: Mapped[int | None] = mapped_column(
        ForeignKey("connector_credential_pair.id", ondelete="CASCADE"), nullable=True
    )

    cc_pair: Mapped["ConnectorCredentialPair | None"] = relationship(
        "ConnectorCredentialPair", back_populates="background_errors"
    )


"""Tables related to Permission Sync"""


class User__ExternalUserGroupId(Base):
    """Maps user info both internal and external to the name of the external group
    This maps the user to all of their external groups so that the external group name can be
    attached to the ACL list matching during query time. User level permissions can be handled by
    directly adding the Onyx user to the doc ACL list"""

    __tablename__ = "user__external_user_group_id"

    user_id: Mapped[UUID] = mapped_column(ForeignKey("user.id"), primary_key=True)
    # These group ids have been prefixed by the source type
    external_user_group_id: Mapped[str] = mapped_column(String, primary_key=True)
    cc_pair_id: Mapped[int] = mapped_column(
        ForeignKey("connector_credential_pair.id"), primary_key=True
    )

    # The group sync attempt that last confirmed this row. A successful sync
    # deletes the rows of its cc-pair that it did not confirm. NULL for rows
    # from before this column existed.
    last_seen_attempt_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)

    __table_args__ = (
        Index(
            "ix_user_external_group_cc_pair_last_seen",
            "cc_pair_id",
            "last_seen_attempt_id",
        ),
    )


class PublicExternalUserGroup(Base):
    """Stores all public external user "groups".

    For example, things like Google Drive folders that are marked
    as `Anyone with the link` or `Anyone in the domain`
    """

    __tablename__ = "public_external_user_group"

    external_user_group_id: Mapped[str] = mapped_column(String, primary_key=True)
    cc_pair_id: Mapped[int] = mapped_column(
        ForeignKey("connector_credential_pair.id", ondelete="CASCADE"), primary_key=True
    )

    # See User__ExternalUserGroupId.last_seen_attempt_id.
    last_seen_attempt_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)

    __table_args__ = (
        Index(
            "ix_public_external_group_cc_pair_last_seen",
            "cc_pair_id",
            "last_seen_attempt_id",
        ),
    )


class UsageReport(Base):
    """This stores metadata about usage reports generated by admin including user who generated
    them as well as the period they cover. The actual zip file of the report is stored as a lo
    using the FileRecord
    """

    __tablename__ = "usage_reports"

    id: Mapped[int] = mapped_column(primary_key=True)
    report_name: Mapped[str] = mapped_column(ForeignKey("file_record.file_id"))
    # The name that an admin gave the report. None shows the period.
    display_name: Mapped[str | None] = mapped_column(String, nullable=True)

    # if None, report was auto-generated
    requestor_user_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("user.id", ondelete="CASCADE"), nullable=True
    )
    time_created: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    period_from: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True)
    )
    period_to: Mapped[datetime.datetime | None] = mapped_column(DateTime(timezone=True))

    requestor = relationship("User")
    file = relationship("FileRecord")


class InputPrompt(Base):
    __tablename__ = "inputprompt"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    prompt: Mapped[str] = mapped_column(String)
    content: Mapped[str] = mapped_column(String)
    active: Mapped[bool] = mapped_column(Boolean)
    user: Mapped[User | None] = relationship("User", back_populates="input_prompts")
    is_public: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    user_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("user.id", ondelete="CASCADE"), nullable=True
    )

    __table_args__ = (
        # Unique constraint on (prompt, user_id) for user-owned prompts
        UniqueConstraint("prompt", "user_id", name="uq_inputprompt_prompt_user_id"),
        # Partial unique index for public prompts (user_id IS NULL)
        Index(
            "uq_inputprompt_prompt_public",
            "prompt",
            unique=True,
            postgresql_where=text("user_id IS NULL"),
        ),
    )


class InputPrompt__User(Base):
    __tablename__ = "inputprompt__user"

    input_prompt_id: Mapped[int] = mapped_column(
        ForeignKey("inputprompt.id"), primary_key=True
    )
    user_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("user.id"), primary_key=True
    )
    disabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)


class Project__UserFile(Base):
    __tablename__ = "project__user_file"

    project_id: Mapped[int] = mapped_column(
        ForeignKey("user_project.id"), primary_key=True
    )
    user_file_id: Mapped[UUID] = mapped_column(
        ForeignKey("user_file.id"), primary_key=True
    )
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    __table_args__ = (
        Index(
            "ix_project__user_file_project_id_created_at",
            project_id,
            created_at.desc(),
        ),
    )


class UserProject(Base):
    __tablename__ = "user_project"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    user_id: Mapped[UUID | None] = mapped_column(ForeignKey("user.id"), nullable=False)
    name: Mapped[str] = mapped_column(nullable=False)
    description: Mapped[str] = mapped_column(nullable=True)
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    # The project's place in its owner's list, lowest first. Null until the
    # user orders the list: those projects come last, by id. The column is as
    # old as the table (`9aadf32dfeb4`, when it was `user_folder`), so it
    # needs no migration; rows from then can hold 0.
    display_priority: Mapped[int | None] = mapped_column(Integer, nullable=True)
    user: Mapped["User"] = relationship(back_populates="projects")
    user_files: Mapped[list["UserFile"]] = relationship(
        "UserFile",
        secondary=Project__UserFile.__table__,
        back_populates="projects",
    )
    # Newest activity first, as the sidebar lists chats: the order a dragged
    # chat is shown in before the server confirms its move.
    chat_sessions: Mapped[list["ChatSession"]] = relationship(
        "ChatSession",
        back_populates="project",
        lazy="selectin",
        order_by="desc(ChatSession.time_updated)",
    )
    instructions: Mapped[str] = mapped_column(String)


class UserFile(Base):
    __tablename__ = "user_file"
    id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True)
    user_id: Mapped[UUID | None] = mapped_column(ForeignKey("user.id"), nullable=False)
    assistants: Mapped[list["Persona"]] = relationship(
        "Persona",
        secondary=Persona__UserFile.__table__,
        back_populates="user_files",
    )
    file_id: Mapped[str] = mapped_column(nullable=False)
    name: Mapped[str] = mapped_column(nullable=False)
    created_at: Mapped[datetime.datetime] = mapped_column(
        default=lambda: datetime.datetime.now(datetime.timezone.utc)
    )
    user: Mapped["User"] = relationship(back_populates="files")
    token_count: Mapped[int | None] = mapped_column(Integer, nullable=True)

    file_type: Mapped[str] = mapped_column(String, nullable=False)

    status: Mapped[UserFileStatus] = mapped_column(
        Enum(UserFileStatus, native_enum=False, name="userfilestatus"),
        nullable=False,
        default=UserFileStatus.PROCESSING,
    )
    # Pickups by the processing task. Counted before the slow work, so a
    # worker the kernel kills mid-file still spent one.
    processing_attempts: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    # Privacy is decided when the file is uploaded, from the toggle state, so
    # an attachment made before the session exists is already private.
    incognito: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    # Which session cleans it up. NULL until the session is created on the
    # first message and adopts it. No foreign key: the session row is deleted
    # first and these must outlive it to be swept.
    incognito_session_id: Mapped[UUID | None] = mapped_column(
        PGUUID(as_uuid=True), nullable=True, default=None
    )
    needs_project_sync: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False
    )
    needs_persona_sync: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False
    )
    # reindex-port dirty bit: the secondary index is stale/missing for this file (content
    # and/or ACL). The reconciler drains it; the swap waits on it. (Document has an ACL-only
    # analog, secondary_only_sync_pending — this one is broader, hence "reconcile".)
    secondary_reconcile_pending: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    last_project_sync_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    chunk_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    last_accessed_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    link_url: Mapped[str | None] = mapped_column(String, nullable=True)
    content_type: Mapped[str | None] = mapped_column(String, nullable=True)
    # The PDF of a PowerPoint or Word file (FileOrigin.CHAT_FILE_PREVIEW),
    # from its first conversion, with the user file's deletes. Served only
    # through the file's own preview requests
    # (`GET /chat/file/{file_id}?preview=pdf`, `POST .../preview`).
    preview_file_id: Mapped[str | None] = mapped_column(
        String,
        ForeignKey("file_record.file_id", ondelete="SET NULL"),
        nullable=True,
        unique=True,
    )

    projects: Mapped[list["UserProject"]] = relationship(
        "UserProject",
        secondary=Project__UserFile.__table__,
        back_populates="user_files",
        lazy="selectin",
    )

    __table_args__ = (
        # Declared here as well as in the migration so autogenerate does not
        # read it as a stray index and propose dropping it.
        Index(
            "ix_user_file_incognito_sweep",
            "incognito_session_id",
            "status",
            "last_accessed_at",
            postgresql_where=text("incognito"),
        ),
        Index(
            "ix_user_file_secondary_reconcile_pending",
            "id",
            postgresql_where=text("secondary_reconcile_pending IS TRUE"),
        ),
        # back the port scheduler's per-user cursor scan + COMPLETED enumeration
        Index("ix_user_file_user_status_id", "user_id", "status", "id"),
        Index(
            "ix_user_file_user_id_completed",
            "user_id",
            postgresql_where=text("status = 'COMPLETED'"),
        ),
        # Backs the lookup of a chat file's user file (several can share one
        # file), as for its preview (db/chat.py:get_chat_file_preview_row).
        Index("ix_user_file_file_id", "file_id"),
    )


"""
Multi-tenancy related tables
"""


class PublicBase(DeclarativeBase):
    """Base for globally-shared tables living in the `public` schema.

    These are *not* per-tenant: there is exactly one copy of each, in the catalog
    database. They are deliberately kept off `Base` so that:

      - the per-tenant Alembic tree (whose target_metadata is `Base.metadata`) never
        considers creating them inside a tenant schema, and
      - the `alembic_tenants` tree (target_metadata `PublicBase.metadata`) can actually
        autogenerate against them.

    Access these only through `get_catalog_session()`. A tenant-scoped session lands on
    whichever database that tenant lives on — the same one today, but the wrong one
    once the tenant has been moved to another shard.

    OAuthProviderClient uses POSTGRES_DEFAULT_SCHEMA on single-tenant installations.
    """

    __abstract__ = True


class OAuthProviderClient(PublicBase):
    __tablename__ = "oauth_provider_client"
    __table_args__ = (
        Index(
            "ix_oauth_provider_client_awaiting_grant_created_at",
            "created_at",
            postgresql_where=text("awaiting_grant"),
        ),
        Index(
            "ix_oauth_provider_client_awaiting_grant_source",
            "registration_source",
            "created_at",
            postgresql_where=text("awaiting_grant"),
        ),
        {"schema": "public" if MULTI_TENANT else POSTGRES_DEFAULT_SCHEMA},
    )

    client_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    client_metadata: Mapped[dict[str, Any]] = mapped_column(
        postgresql.JSONB(), nullable=False
    )
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    last_used_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False, index=True
    )
    # True from registration until the client redeems its first grant. Rows
    # that existed before this column default to False.
    awaiting_grant: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    # SHA-256 of the network that registered the client. NULL when the
    # request had no public client address.
    registration_source: Mapped[str | None] = mapped_column(String(64))


# Strictly keeps track of the tenant that a given user will authenticate to.
class UserTenantMapping(PublicBase):
    __tablename__ = "user_tenant_mapping"
    __table_args__ = ({"schema": "public"},)

    email: Mapped[str] = mapped_column(String, nullable=False, primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String, nullable=False, primary_key=True)
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)

    @validates("email")
    def validate_email(self, key: str, value: str) -> str:  # noqa: ARG002
        return value.lower() if value else value


class UserTenantMappingOAuthAccount(PublicBase):
    """Copy of an `OAuthAccount` subject, which survives an email change at the
    provider, keyed to the mapping row it authenticates. The primary key holds
    one mapping per subject. ON UPDATE CASCADE follows an email rekey, and ON
    DELETE CASCADE drops the link with its membership. Widths mirror the source
    columns."""

    __tablename__ = "user_tenant_mapping_oauth_account"

    oauth_name: Mapped[str] = mapped_column(
        String(length=100), nullable=False, primary_key=True
    )
    account_id: Mapped[str] = mapped_column(
        String(length=320), nullable=False, primary_key=True
    )
    email: Mapped[str] = mapped_column(String, nullable=False)
    tenant_id: Mapped[str] = mapped_column(String, nullable=False)

    __table_args__ = (
        ForeignKeyConstraint(
            ["email", "tenant_id"],
            [
                "public.user_tenant_mapping.email",
                "public.user_tenant_mapping.tenant_id",
            ],
            ondelete="CASCADE",
            onupdate="CASCADE",
        ),
        Index("ix_user_tenant_mapping_oauth_account_mapping", "email", "tenant_id"),
        {"schema": "public"},
    )


class AvailableTenant(PublicBase):
    __tablename__ = "available_tenant"
    __table_args__ = ({"schema": "public"},)
    """
    These entries will only exist ephemerally and are meant to be picked up by new users on registration.
    """

    tenant_id: Mapped[str] = mapped_column(String, primary_key=True, nullable=False)
    alembic_version: Mapped[str] = mapped_column(String, nullable=False)
    date_created: Mapped[datetime.datetime] = mapped_column(DateTime, nullable=False)
    # Which physical database this pre-provisioned schema was actually created on.
    # A pooled tenant is bound to the shard it was built on and cannot be handed out
    # as living anywhere else.
    shard_name: Mapped[str | None] = mapped_column(String, nullable=True)


class TenantSchemaSnapshot(PublicBase):
    """SQL dump of a shard's template schema at one head revision, written by the
    rollout job. apply_snapshot builds a tenant schema from it instead of replaying
    the migration chain. The newest two per shard are kept so the image being
    replaced keeps its own snapshot until the rollout completes."""

    __tablename__ = "tenant_schema_snapshot"
    __table_args__ = (
        UniqueConstraint("shard_name", "alembic_revision"),
        {"schema": "public"},
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    shard_name: Mapped[str] = mapped_column(String, nullable=False)
    alembic_revision: Mapped[str] = mapped_column(String, nullable=False)
    dump: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


# This is a mapping from tenant IDs to anonymous user paths
class TenantAnonymousUserPath(PublicBase):
    __tablename__ = "tenant_anonymous_user_path"
    __table_args__ = ({"schema": "public"},)

    tenant_id: Mapped[str] = mapped_column(String, primary_key=True, nullable=False)
    anonymous_user_path: Mapped[str] = mapped_column(
        String, nullable=False, unique=True
    )


class TenantSSODomain(PublicBase):
    """Email domain to workspace, so the cloud login page can route someone who
    has no account yet. Projected from each provider's allowed_email_domains,
    which is per-tenant and therefore unreadable before a workspace is known.

    A row only routes once `verified_at` is set: a workspace proves control of
    the domain by publishing a DNS TXT record for it before strangers on the
    domain are routed in and auto-provisioned.
    """

    __tablename__ = "tenant_sso_domain"
    __table_args__ = (
        # Only one workspace can hold a domain as VERIFIED. Several may hold it
        # pending (unverified), so a squatter's pending claim cannot block the
        # real owner from verifying and taking it.
        Index(
            "uq_tenant_sso_domain_verified",
            "domain",
            unique=True,
            postgresql_where=text("verified_at IS NOT NULL"),
        ),
        {"schema": "public"},
    )

    tenant_id: Mapped[str] = mapped_column(String, primary_key=True, nullable=False)
    domain: Mapped[str] = mapped_column(String, primary_key=True, nullable=False)
    verified_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


# Lifetime invite counter per tenant. Incremented atomically on every
# invite reservation; never decremented — removals do not free quota, so
# loops of invite → remove → invite cannot bypass the trial cap.
class TenantInviteCounter(PublicBase):
    __tablename__ = "tenant_invite_counter"
    __table_args__ = {"schema": "public"}

    tenant_id: Mapped[str] = mapped_column(String, primary_key=True)
    total_invites_sent: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    updated_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )


# Maps a tenant to the physical database ("shard") holding its schema.
# A tenant with no row here lives on the default shard, so this table stays empty
# until tenants are actually migrated — no backfill is required.
class TenantShard(PublicBase):
    __tablename__ = "tenant_shard"
    __table_args__ = ({"schema": "public"},)

    tenant_id: Mapped[str] = mapped_column(String, primary_key=True)
    shard_name: Mapped[str] = mapped_column(String, nullable=False)
    updated_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )


class MCPServer(Base):
    """Model for storing MCP server configurations"""

    __tablename__ = "mcp_server"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    # The integration that the server serves. An integration can have many
    # servers, which share its sign-in.
    integration_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey(
            "integration.id", ondelete="CASCADE", name="fk_mcp_server_integration"
        ),
        nullable=False,
        index=True,
    )
    # Off: the server gives no tools and no scopes to its integration.
    enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )
    # Owner email of user who configured this server
    owner: Mapped[str] = mapped_column(String, nullable=False)
    name: Mapped[str] = mapped_column(String, nullable=False)
    description: Mapped[str | None] = mapped_column(String, nullable=True)
    server_url: Mapped[str] = mapped_column(String, nullable=False)
    # Transport type for connecting to the MCP server
    transport: Mapped[MCPTransport | None] = mapped_column(
        Enum(MCPTransport, native_enum=False), nullable=True
    )
    # Send the chat session ID and the chat's file IDs in the MCP _meta of
    # each tool call.
    sends_chat_file_ids: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    # The sign-in columns below are old: integration and integration_oauth_client
    # hold sign-in now. They stay mapped for a rollback, and a read raises.
    # Auth type: "none", "api_token", or "oauth"
    auth_type: Mapped[MCPAuthenticationType | None] = mapped_column(
        Enum(MCPAuthenticationType, native_enum=False),
        nullable=True,
        deferred=True,
        deferred_raiseload=True,
    )
    # Who performs authentication for this server (ADMIN or PER_USER)
    auth_performer: Mapped[MCPAuthenticationPerformer | None] = mapped_column(
        Enum(MCPAuthenticationPerformer, native_enum=False),
        nullable=True,
        deferred=True,
        deferred_raiseload=True,
    )
    oauth_provider_mode: Mapped[MCPOAuthProviderMode] = mapped_column(
        Enum(MCPOAuthProviderMode, native_enum=False),
        nullable=False,
        server_default=MCPOAuthProviderMode.AUTO_DISCOVERY.value,
        deferred=True,
        deferred_raiseload=True,
    )
    oauth_authorization_endpoint: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
        deferred=True,
        deferred_raiseload=True,
    )
    oauth_token_endpoint: Mapped[str | None] = mapped_column(
        Text, nullable=True, deferred=True, deferred_raiseload=True
    )
    oauth_scopes_override: Mapped[list[str] | None] = mapped_column(
        postgresql.JSONB(),
        nullable=True,
        deferred=True,
        deferred_raiseload=True,
    )
    oauth_additional_auth_params: Mapped[dict[str, str] | None] = mapped_column(
        postgresql.JSONB(),
        nullable=True,
        deferred=True,
        deferred_raiseload=True,
    )
    # CIMD makes the authorization server fetch this deployment's client metadata
    # document. When off, auto-discovery registers through DCR instead.
    oauth_cimd_enabled: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
        server_default=text("true"),
        deferred=True,
        deferred_raiseload=True,
    )
    # Status tracking for configuration flow
    status: Mapped[MCPServerStatus] = mapped_column(
        Enum(MCPServerStatus, native_enum=False),
        nullable=False,
        server_default="CREATED",
    )
    # Whether the Craft agent may use this server (admin-controlled)
    available_in_craft: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    # Admin connection config - used for the config page
    # and (when applicable) admin-managed auth
    # and (when applicable) per-user auth
    admin_connection_config_id: Mapped[int | None] = mapped_column(
        Integer,
        ForeignKey("mcp_connection_config.id", ondelete="SET NULL"),
        nullable=True,
        deferred=True,
        deferred_raiseload=True,
    )

    # When True, any user may add this server's tools to their agents.
    # When False, access is limited to the linked users / user_groups.
    is_public: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true"
    )

    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
    # The last listing that answered for the server; None until one does, and
    # again after the server goes off or moves.
    last_refreshed_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    current_actions: Mapped[list["Tool"]] = relationship(
        "Tool", back_populates="mcp_server", cascade="all, delete-orphan"
    )
    # Many-to-many relationships for access control
    user_groups: Mapped[list["UserGroup"]] = relationship(
        "UserGroup",
        secondary="mcp_server__user_group",
        back_populates="accessible_mcp_servers",
    )


class MCPServer__UserGroup(Base):
    __tablename__ = "mcp_server__user_group"
    mcp_server_id: Mapped[int] = mapped_column(
        ForeignKey("mcp_server.id"), primary_key=True
    )
    user_group_id: Mapped[int] = mapped_column(
        ForeignKey("user_group.id"), primary_key=True
    )


class MCPConnectionConfig(Base):
    """Model for storing MCP connection configurations (credentials, auth data)"""

    __tablename__ = "mcp_connection_config"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    # Server this config is for (nullable for template configs)
    mcp_server_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("mcp_server.id", ondelete="CASCADE"), nullable=True
    )
    # User email this config is for (empty for admin configs and templates)
    user_email: Mapped[str] = mapped_column(String, nullable=False, default="")
    # Config data stored as JSON
    # Format: {
    #   "refresh_token": "<token>",  # OAuth only
    #   "access_token": "<token>",   # OAuth only
    #   "headers": {"key": "value", "key2": "value2"},
    #   "header_template": {"Authorization": "Bearer {api_key}"}, # shared API-token config
    #   "api_token": "<token>",  # shared API-token config
    #   "header_substitutions": {"<key>": "<value>"}, # stored header template substitutions
    #   "request_body": ["path/in/body:value", "path2/in2/body2:value2"] # TBD
    #   "client_id": "<id>",  # For dynamically registered OAuth clients
    #   "client_secret": "<secret>",  # For confidential clients
    #   "registration_access_token": "<token>",  # For managing registration
    #   "registration_client_uri": "<uri>",  # For managing registration
    # }
    config: Mapped[SensitiveValue[dict[str, Any]] | None] = mapped_column(
        EncryptedJson(), nullable=False, default=dict
    )

    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (
        Index("ix_mcp_connection_config_user_email", "user_email"),
        Index("ix_mcp_connection_config_server_user", "mcp_server_id", "user_email"),
    )


"""
Permission Sync Tables
"""


class DocPermissionSyncAttempt(Base):
    """
    Represents an attempt to sync document permissions for a connector credential pair.
    Similar to IndexAttempt but specifically for document permission syncing operations.
    """

    __tablename__ = "doc_permission_sync_attempt"

    id: Mapped[int] = mapped_column(primary_key=True)

    connector_credential_pair_id: Mapped[int] = mapped_column(
        ForeignKey("connector_credential_pair.id"),
        nullable=False,
    )

    # Status of the sync attempt
    status: Mapped[PermissionSyncStatus] = mapped_column(
        Enum(PermissionSyncStatus, native_enum=False, index=True)
    )

    # Counts for tracking progress
    total_docs_synced: Mapped[int | None] = mapped_column(Integer, default=0)
    docs_with_permission_errors: Mapped[int | None] = mapped_column(Integer, default=0)

    # Error information if sync fails
    error_message: Mapped[str | None] = mapped_column(Text, default=None)
    full_exception_trace: Mapped[str | None] = mapped_column(Text, default=None)

    # Timestamps
    time_created: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        index=True,
    )
    time_started: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )
    time_finished: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )
    # Lease renewed by the running worker; the reaper fails the attempt when it expires
    heartbeat_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )
    # Last time the sync fetched or wrote something; the counts above are written with it
    last_progress_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )

    celery_task_id: Mapped[str | None] = mapped_column(String, default=None)

    # Relationships
    connector_credential_pair: Mapped[ConnectorCredentialPair] = relationship(
        "ConnectorCredentialPair"
    )

    __table_args__ = (
        Index(
            "ix_permission_sync_attempt_latest_for_cc_pair",
            "connector_credential_pair_id",
            "time_created",
        ),
        # At most one open attempt per cc_pair: this is the doc permission sync lock
        Index(
            "uq_doc_permission_sync_attempt_open_cc_pair",
            "connector_credential_pair_id",
            unique=True,
            postgresql_where=text("status IN ('NOT_STARTED', 'IN_PROGRESS')"),
        ),
        Index(
            "ix_permission_sync_attempt_status_time",
            "status",
            desc("time_finished"),
        ),
    )

    def __repr__(self) -> str:
        return f"<DocPermissionSyncAttempt(id={self.id!r}, status={self.status!r})>"

    def is_finished(self) -> bool:
        return self.status.is_terminal()


class ExternalGroupPermissionSyncAttempt(Base):
    """
    Represents an attempt to sync external group memberships for users.
    This tracks the syncing of user-to-external-group mappings across connectors.
    """

    __tablename__ = "external_group_permission_sync_attempt"

    id: Mapped[int] = mapped_column(primary_key=True)

    # Can be tied to a specific connector or be a global group sync
    connector_credential_pair_id: Mapped[int | None] = mapped_column(
        ForeignKey("connector_credential_pair.id"),
        nullable=True,  # Nullable for global group syncs across all connectors
    )

    # Status of the group sync attempt
    status: Mapped[PermissionSyncStatus] = mapped_column(
        Enum(PermissionSyncStatus, native_enum=False, index=True)
    )

    # Counts for tracking progress
    total_users_processed: Mapped[int | None] = mapped_column(Integer, default=0)
    total_groups_processed: Mapped[int | None] = mapped_column(Integer, default=0)
    total_group_memberships_synced: Mapped[int | None] = mapped_column(
        Integer, default=0
    )

    # Error information if sync fails
    error_message: Mapped[str | None] = mapped_column(Text, default=None)
    full_exception_trace: Mapped[str | None] = mapped_column(Text, default=None)

    # Timestamps
    time_created: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        index=True,
    )
    time_started: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )
    time_finished: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )
    # Lease renewed by the running worker; the reaper fails the attempt when it expires
    heartbeat_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )
    # Last time the sync fetched or wrote something; the counts above are written with it
    last_progress_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )

    celery_task_id: Mapped[str | None] = mapped_column(String, default=None)

    # Relationships
    connector_credential_pair: Mapped[ConnectorCredentialPair | None] = relationship(
        "ConnectorCredentialPair"
    )

    __table_args__ = (
        Index(
            "ix_group_sync_attempt_cc_pair_time",
            "connector_credential_pair_id",
            "time_created",
        ),
        # At most one open attempt per cc_pair: this is the group sync lock
        Index(
            "uq_group_sync_attempt_open_cc_pair",
            "connector_credential_pair_id",
            unique=True,
            postgresql_where=text("status IN ('NOT_STARTED', 'IN_PROGRESS')"),
        ),
        Index(
            "ix_group_sync_attempt_status_time",
            "status",
            desc("time_finished"),
        ),
    )

    def __repr__(self) -> str:
        return f"<ExternalGroupPermissionSyncAttempt(id={self.id!r}, status={self.status!r})>"

    def is_finished(self) -> bool:
        return self.status.is_terminal()


class SyncAttemptError(Base):
    """A user or group that a group sync skipped whole because the source
    could not read it."""

    __tablename__ = "sync_attempt_error"

    id: Mapped[int] = mapped_column(primary_key=True)
    external_group_sync_attempt_id: Mapped[int] = mapped_column(
        ForeignKey("external_group_permission_sync_attempt.id", ondelete="CASCADE"),
        nullable=False,
    )
    # Copied from the attempt so a pair's errors read from one index.
    connector_credential_pair_id: Mapped[int] = mapped_column(
        ForeignKey("connector_credential_pair.id", ondelete="CASCADE"),
        nullable=False,
    )
    entity_kind: Mapped[SyncEntityKind] = mapped_column(
        Enum(
            SyncEntityKind,
            native_enum=False,
            values_callable=lambda x: [e.value for e in x],
        ),
        nullable=False,
    )
    entity_id: Mapped[str] = mapped_column(String, nullable=False)
    entity_name: Mapped[str | None] = mapped_column(String, nullable=True)
    failure_message: Mapped[str] = mapped_column(Text, nullable=False)
    time_created: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    is_resolved: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    resolved_reason: Mapped[SyncAttemptErrorResolvedReason | None] = mapped_column(
        Enum(
            SyncAttemptErrorResolvedReason,
            native_enum=False,
            values_callable=lambda x: [e.value for e in x],
        ),
        nullable=True,
    )
    resolved_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    __table_args__ = (
        Index(
            "ix_sync_attempt_error_cc_pair_attempt",
            "connector_credential_pair_id",
            "external_group_sync_attempt_id",
        ),
        # The feed, its counts and run resolve read by attempt alone.
        Index("ix_sync_attempt_error_attempt", "external_group_sync_attempt_id"),
    )


class License(Base):
    """Stores the signed license blob (singleton pattern - only one row)."""

    __tablename__ = "license"
    __table_args__ = (
        # Singleton pattern - unique index on constant ensures only one row
        Index("idx_license_singleton", text("(true)"), unique=True),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    license_data: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class TenantUsage(Base):
    """
    The old per-week usage table. This release does not read or write it:
    ``TenantUsageCounter`` replaced it. It is kept for one release because
    old pods still use it during the rolling deploy. See TECH-DEBT.md.
    """

    __tablename__ = "tenant_usage"

    id: Mapped[int] = mapped_column(primary_key=True)

    # The start of the usage tracking window (e.g., start of the week in UTC)
    window_start: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, index=True
    )

    # Cumulative LLM usage cost in cents for the window
    llm_cost_cents: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)

    # Number of chunks indexed during the window
    chunks_indexed: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    # Number of API calls using API keys or Personal Access Tokens
    api_calls: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    # Number of non-streaming API calls (more expensive operations)
    non_streaming_api_calls: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0
    )

    # Last updated timestamp for tracking freshness
    updated_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (
        # Ensure only one row per window start (tenant_id is in the schema name)
        UniqueConstraint("window_start", name="uq_tenant_usage_window"),
    )


# A period that never ends has no window_end. Postgres treats two NULLs as
# different, so the unique index keys it as infinity, which no real end can
# equal. Upserts must name this exact expression as the conflict target.
TENANT_USAGE_COUNTER_PERIOD_END_KEY = text(
    "COALESCE(window_end, 'infinity'::timestamp with time zone)"
)


class TenantUsageCounter(Base):
    """
    How much of one usage type a tenant used in one period, for tenant usage
    limits. One row per usage type per period. The tenant is the schema.
    """

    __tablename__ = "tenant_usage_counter"

    id: Mapped[int] = mapped_column(primary_key=True)
    usage_type: Mapped[UsageType] = mapped_column(
        Enum(
            UsageType,
            native_enum=False,
            length=40,
            values_callable=lambda x: [e.value for e in x],
        ),
        nullable=False,
    )
    # Whether the period follows the calendar or the tenant's trial start. Part
    # of the key, so two kinds of period that start at the same time stay apart.
    window_anchor: Mapped[WindowAnchor] = mapped_column(
        Enum(
            WindowAnchor,
            native_enum=False,
            length=20,
            values_callable=lambda x: [e.value for e in x],
        ),
        nullable=False,
    )
    window_start: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    # When the period ends, and so when the limit opens again. None means the
    # period never ends.
    window_end: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # Exact decimal, so many small additions do not drift.
    amount: Mapped[float] = mapped_column(
        Numeric(18, 6, asdecimal=False), nullable=False
    )
    updated_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    __table_args__ = (
        # One row per usage type per period.
        Index(
            "uq_tenant_usage_counter_period",
            "usage_type",
            "window_anchor",
            "window_start",
            TENANT_USAGE_COUNTER_PERIOD_END_KEY,
            unique=True,
        ),
    )


# Coalesced so the dedup indexes collapse NULLs on Postgres before 15 (no
# NULLS NOT DISTINCT). Upserts must name this exact expression as the conflict target.
USAGE_MODEL_CONFIGURATION_KEY = text("COALESCE(model_configuration_id, 0)")


class UserUsage(Base):
    """Daily user and system LLM usage rollup. ``user_usage`` is a legacy
    physical name retained for deployment compatibility; partial indexes
    provide each actor kind's accumulation key.
    """

    __tablename__ = "user_usage"

    id: Mapped[int] = mapped_column(primary_key=True)

    # No index=True: uq_user_usage_dims (user_id-first) covers user-only lookups.
    user_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("user.id", ondelete="SET NULL"), nullable=True
    )
    actor_kind: Mapped[UsageActorKind] = mapped_column(
        Enum(UsageActorKind, native_enum=False),
        nullable=False,
        default=UsageActorKind.USER,
        server_default=UsageActorKind.USER.value,
    )
    system_attribution: Mapped[SystemUsageAttribution | None] = mapped_column(
        Enum(SystemUsageAttribution, native_enum=False), nullable=True
    )

    window_start: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, index=True
    )

    model: Mapped[str] = mapped_column(String, nullable=False)
    flow: Mapped[str] = mapped_column(String, nullable=False)
    # '' not NULL: unique index dedups pre-PG15 without NULLS NOT DISTINCT.
    provider: Mapped[str] = mapped_column(
        String, nullable=False, default="", server_default=""
    )
    # Incognito-turn spend accumulates in its own rows so reporting can label
    # it. Budget readers sum across both values.
    incognito: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    # The saved model the call ran; None when unknown. Not a FK: a deleted
    # configuration keeps its id here, which is harmless since ids are never reused.
    model_configuration_id: Mapped[int | None] = mapped_column(Integer(), nullable=True)

    input_tokens: Mapped[int] = mapped_column(BigInteger, nullable=False)
    output_tokens: Mapped[int] = mapped_column(BigInteger, nullable=False)
    cache_read_tokens: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0
    )
    cache_creation_tokens: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0
    )
    cost_cents: Mapped[float] = mapped_column(
        Numeric(18, 6, asdecimal=False), nullable=False, default=0.0
    )

    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    __table_args__ = (
        CheckConstraint(
            "(actor_kind = 'USER' AND system_attribution IS NULL) OR "
            "(actor_kind = 'SYSTEM' AND user_id IS NULL "
            f"AND system_attribution IN ('{SystemUsageAttribution.ATTRIBUTED.value}', "
            f"'{SystemUsageAttribution.UNATTRIBUTED.value}') "
            "AND incognito = false)",
            name="ck_user_usage_actor",
        ),
        Index(
            "uq_user_usage_dims",
            "user_id",
            "window_start",
            "model",
            "flow",
            "provider",
            "incognito",
            USAGE_MODEL_CONFIGURATION_KEY,
            unique=True,
            postgresql_where=text("actor_kind = 'USER'"),
        ),
        Index(
            "uq_system_usage_dims",
            "system_attribution",
            "window_start",
            "model",
            "flow",
            "provider",
            USAGE_MODEL_CONFIGURATION_KEY,
            unique=True,
            postgresql_where=text("actor_kind = 'SYSTEM'"),
        ),
    )


class ModelCostOverride(Base):
    """Admin-set per-model rates that supersede litellm pricing.

    Negotiated enterprise rates win over litellm's published numbers, so cost
    computation consults this table before falling back to litellm.
    """

    __tablename__ = "model_cost_override"

    id: Mapped[int] = mapped_column(primary_key=True)

    # One override per model configuration; it goes away with its model.
    model_configuration_id: Mapped[int] = mapped_column(
        ForeignKey("model_configuration.id", ondelete="CASCADE"),
        nullable=False,
    )

    # Rates in USD per million tokens.
    input_cost_per_mtok: Mapped[float] = mapped_column(
        Numeric(18, 6, asdecimal=False), nullable=False
    )
    output_cost_per_mtok: Mapped[float] = mapped_column(
        Numeric(18, 6, asdecimal=False), nullable=False
    )
    # Cache-read rate; null bills cache reads at the input rate (litellm default).
    cache_read_cost_per_mtok: Mapped[float | None] = mapped_column(
        Numeric(18, 6, asdecimal=False), nullable=True
    )

    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    model_configuration: Mapped["ModelConfiguration"] = relationship(
        "ModelConfiguration"
    )

    __table_args__ = (
        UniqueConstraint(
            "model_configuration_id",
            name="uq_model_cost_override_model_configuration_id",
        ),
    )


"""Tables related to Build Mode (CLI Agent Platform)"""


class BuildSession(Base):
    """Stores metadata about CLI agent build sessions."""

    __tablename__ = "build_session"

    id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), primary_key=True, default=uuid4
    )
    user_id: Mapped[UUID | None] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("user.id", ondelete="CASCADE"), nullable=True
    )
    name: Mapped[str | None] = mapped_column(String, nullable=True)
    status: Mapped[BuildSessionStatus] = mapped_column(
        Enum(BuildSessionStatus, native_enum=False, name="buildsessionstatus"),
        nullable=False,
        default=BuildSessionStatus.ACTIVE,
    )
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    last_activity_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )
    nextjs_port: Mapped[int | None] = mapped_column(Integer, nullable=True)
    sharing_scope: Mapped[SharingScope] = mapped_column(
        String,
        nullable=False,
        default=SharingScope.PRIVATE,
        server_default="private",
    )
    # Distinguishes user-initiated sessions from sessions created by
    # non-interactive callers (scheduled-tasks executor, Slack bot). The
    # Craft sidebar filters on origin == INTERACTIVE.
    origin: Mapped[SessionOrigin] = mapped_column(
        Enum(SessionOrigin, native_enum=False, name="sessionorigin"),
        nullable=False,
        default=SessionOrigin.INTERACTIVE,
        server_default="INTERACTIVE",
    )
    # opencode-serve session id (populated lazily on first message) +
    # user's LLM choice (sent as the per-prompt model override on
    # opencode's prompt_async).
    opencode_session_id: Mapped[str | None] = mapped_column(String, nullable=True)
    agent_provider: Mapped[str | None] = mapped_column(String, nullable=True)
    agent_model: Mapped[str | None] = mapped_column(String, nullable=True)
    skills_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    mcp_config_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)

    # Relationships
    user: Mapped[User | None] = relationship("User", foreign_keys=[user_id])
    artifacts: Mapped[list["Artifact"]] = relationship(
        "Artifact", back_populates="session", cascade="all, delete-orphan"
    )
    receipts: Mapped[list["ActionReceipt"]] = relationship(
        "ActionReceipt", back_populates="session", cascade="all, delete-orphan"
    )
    messages: Mapped[list["BuildMessage"]] = relationship(
        "BuildMessage", back_populates="session", cascade="all, delete-orphan"
    )
    snapshots: Mapped[list["Snapshot"]] = relationship(
        "Snapshot", back_populates="session", cascade="all, delete-orphan"
    )

    __table_args__ = (
        # Composite index supports the Craft sidebar query:
        #   user_id = ? AND origin = ? ORDER BY created_at DESC LIMIT ?
        # Replaces the original (user_id, created_at desc) index.
        Index(
            "ix_build_session_user_origin_created",
            "user_id",
            "origin",
            desc("created_at"),
        ),
        Index("ix_build_session_status", "status"),
        # Durable port reservation: allocation retries on collision instead of
        # trusting the application-level scan. Scoped per user — ports only
        # collide within one user's sandbox.
        Index(
            "uq_build_session_nextjs_port",
            "user_id",
            "nextjs_port",
            unique=True,
            postgresql_where=text("nextjs_port IS NOT NULL"),
        ),
    )


class Sandbox(Base):
    """Stores sandbox container metadata for users (one sandbox per user)."""

    __tablename__ = "sandbox"

    id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), primary_key=True, default=uuid4
    )
    user_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("user.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
    )
    container_id: Mapped[str | None] = mapped_column(String, nullable=True)
    status: Mapped[SandboxStatus] = mapped_column(
        Enum(SandboxStatus, native_enum=False, name="sandboxstatus"),
        nullable=False,
        default=SandboxStatus.PROVISIONING,
    )
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    last_heartbeat: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    skills_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    mcp_config_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)

    encrypted_pat: Mapped[SensitiveValue[str] | None] = mapped_column(
        EncryptedString(), nullable=True
    )

    # Attempt number: incremented (under the per-user reservation lock) each
    # time a new provisioning attempt is authorized. Every status write names
    # the attempt it belongs to and only applies while the row still holds
    # that number, so an old attempt can never overwrite a newer attempt's
    # outcome. Backend runtime deletes are name-keyed and best-effort
    # serialized by the provisioning lock; a wrongly deleted pod self-heals
    # through unhealthy-RUNNING recovery.
    provisioning_attempt_number: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    # When the current attempt was authorized; a committed PROVISIONING row
    # whose attempt is older than the managers' bounded waits is dead and may
    # be taken over. Failure diagnostics live in logs (keyed by sandbox ID +
    # attempt number), not here.
    provisioning_started_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    cleanup_checkpoint: Mapped[dict[str, int | str | None] | None] = mapped_column(
        PGJSONB, nullable=True
    )
    # Plugins the run-time skill limit left out of the content behind
    # skills_hash. Written together with skills_hash.
    skill_omissions: Mapped[list[SkillOmission]] = mapped_column(
        PydanticListType(SkillOmission),
        nullable=False,
        default=list,
        server_default=text("'[]'::jsonb"),
    )

    # Relationships
    user: Mapped[User] = relationship("User")

    __table_args__ = (
        Index("ix_sandbox_status", "status"),
        Index("ix_sandbox_container_id", "container_id"),
    )


class Artifact(Base):
    """Stores metadata about artifacts generated by CLI agents."""

    __tablename__ = "artifact"

    id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), primary_key=True, default=uuid4
    )
    session_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("build_session.id", ondelete="CASCADE"),
        nullable=False,
    )
    type: Mapped[ArtifactType] = mapped_column(
        Enum(ArtifactType, native_enum=False, name="artifacttype"), nullable=False
    )
    # path of artifact in sandbox relative to outputs/
    path: Mapped[str] = mapped_column(String, nullable=False)
    name: Mapped[str] = mapped_column(String, nullable=False)
    # Turn that last produced or changed this artifact. NULL when the
    # producing turn is unknown.
    turn_index: Mapped[int | None] = mapped_column(Integer, nullable=True)
    size_bytes: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    # Metadata identity from the bounded sandbox inventory; not a content hash.
    source_revision: Mapped[str | None] = mapped_column(String, nullable=True)
    # Highest revision opened by the session owner.
    viewed_revision: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Advances when the source revision changes or a deleted path returns.
    version: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1")
    # Deleted artifacts keep their row so stale cards grey out instead of 404ing.
    deleted: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default="false"
    )
    # Reserved for archived bytes served without the sandbox. NULL until an
    # archive exists.
    archive_file_id: Mapped[str | None] = mapped_column(String, nullable=True)
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    # Relationships
    session: Mapped[BuildSession] = relationship(
        "BuildSession", back_populates="artifacts"
    )

    __table_args__ = (
        Index("ix_artifact_session_created", "session_id", desc("created_at")),
        Index("ix_artifact_type", "type"),
        # Upsert key: one row per file, edits update in place instead of
        # duplicating.
        Index("uq_artifact_session_path", "session_id", "path", unique=True),
    )


class ActionReceipt(Base):
    """Record of one external action a session performed, covering
    write-effect actions and anything that went through an approval.

    Written PENDING before the action executes, finalized CONFIRMED or FAILED
    by the recorder's response and error handling, swept to UNKNOWN when
    orphaned. Only CONFIRMED rows are presented as proof.
    """

    __tablename__ = "action_receipt"

    id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), primary_key=True, default=uuid4
    )
    session_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("build_session.id", ondelete="CASCADE"),
        nullable=False,
    )
    # The gated target this action hit, via the polymorphic ``gated_app``
    # identity row. Goes NULL when that target is deleted, the receipt stays
    # as a record of what happened.
    gated_app_id: Mapped[int | None] = mapped_column(
        Integer,
        ForeignKey("gated_app.id", ondelete="SET NULL"),
        nullable=True,
    )
    integration_id: Mapped[int | None] = mapped_column(
        Integer,
        ForeignKey(
            "integration.id",
            ondelete="SET NULL",
            name="fk_action_receipt_integration_id",
        ),
        nullable=True,
    )
    # The approval that authorized this action, when it went through one.
    approval_id: Mapped[UUID | None] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("action_approval.approval_id", ondelete="SET NULL"),
        nullable=True,
    )
    # Typed action id, e.g. ``slack.messages.write`` or an MCP tool name.
    action_type: Mapped[str] = mapped_column(String, nullable=False)
    # Catalog effect kind (read/write) captured at record time, so the row is
    # self-contained even if the catalog reclassifies later.
    effect: Mapped[str] = mapped_column(String, nullable=False)
    # Human-readable destination, e.g. ``#exec-team`` or ``Google Drive``.
    destination: Mapped[str] = mapped_column(String, nullable=False)
    # Deep link into the destination, when a provider extractor could read one
    # from the response.
    link: Mapped[str | None] = mapped_column(String, nullable=True)
    # Coalescing key so multi-request provider flows (a Slack upload spans
    # several matched requests) collapse into one receipt.
    operation_key: Mapped[str | None] = mapped_column(String, nullable=True)
    status: Mapped[ReceiptStatus] = mapped_column(
        Enum(ReceiptStatus, native_enum=False, name="receiptstatus"),
        nullable=False,
        # Non-native enums store the member NAME, so the default must match it.
        server_default=ReceiptStatus.PENDING.name,
    )
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    session: Mapped[BuildSession] = relationship(
        "BuildSession", back_populates="receipts"
    )

    __table_args__ = (
        Index("ix_action_receipt_session_created", "session_id", desc("created_at")),
        # One receipt per logical operation. NULL keys stay independent rows.
        Index(
            "uq_action_receipt_session_operation",
            "session_id",
            "operation_key",
            unique=True,
            postgresql_where=text("operation_key IS NOT NULL"),
        ),
    )


class Snapshot(Base):
    """Stores metadata about session output snapshots."""

    __tablename__ = "snapshot"

    id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), primary_key=True, default=uuid4
    )
    session_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("build_session.id", ondelete="CASCADE"),
        nullable=False,
    )
    storage_path: Mapped[str] = mapped_column(String, nullable=False)
    size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    # Relationships
    session: Mapped[BuildSession] = relationship(
        "BuildSession", back_populates="snapshots"
    )

    __table_args__ = (
        Index("ix_snapshot_session_created", "session_id", desc("created_at")),
    )


class BuildMessage(Base):
    """Stores messages exchanged in build sessions.

    All message data is stored in message_metadata as JSON (the raw sandbox event packet).
    The turn_index groups all assistant responses under the user prompt they respond to.

    Packet types stored in message_metadata:
    - user_message: {type: "user_message", content: {...}}
    - agent_message: {type: "agent_message", content: {...}} (accumulated from chunks)
    - agent_thought: {type: "agent_thought", content: {...}} (accumulated from chunks)
    - tool_call_progress: {type: "tool_call_progress", status: "completed", ...} (only completed)
    - agent_plan_update: {type: "agent_plan_update", entries: [...]} (upserted, latest only)
    """

    __tablename__ = "build_message"

    id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), primary_key=True, default=uuid4
    )
    session_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("build_session.id", ondelete="CASCADE"),
        nullable=False,
    )
    turn_index: Mapped[int] = mapped_column(Integer, nullable=False)
    type: Mapped[MessageType] = mapped_column(
        Enum(MessageType, native_enum=False, name="messagetype"), nullable=False
    )
    message_metadata: Mapped[dict[str, Any]] = mapped_column(PGJSONB, nullable=False)
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    # Relationships
    session: Mapped[BuildSession] = relationship(
        "BuildSession", back_populates="messages"
    )

    __table_args__ = (
        Index(
            "ix_build_message_session_turn", "session_id", "turn_index", "created_at"
        ),
    )


class ActionApproval(Base):
    """One agent-initiated gated request and its decision.

    ``actions`` is a non-empty JSONB list of :class:`MatchedAction`-shaped
    dicts, sorted strictest-policy-first; ``actions[0]`` drove the gating
    decision. ``decision IS NULL`` is pending (or a proxy-crash orphan).

    A row belongs to a Craft session (``session_id``) or to a command that a
    chat runs in its VM (``chat_session_id`` and ``command_id``).
    """

    __tablename__ = "action_approval"
    __table_args__ = (
        Index("ix_action_approval_session", "session_id"),
        Index("ix_action_approval_chat_command", "chat_session_id", "command_id"),
    )

    approval_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), primary_key=True, default=uuid4
    )
    session_id: Mapped[UUID | None] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("build_session.id", ondelete="CASCADE"),
        nullable=True,
    )
    chat_session_id: Mapped[UUID | None] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey(
            "chat_session.id",
            ondelete="CASCADE",
            name="fk_action_approval_chat_session_id",
        ),
        nullable=True,
    )
    # The VM command whose request waits; set with ``chat_session_id``.
    command_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), nullable=True)
    actions: Mapped[list[dict[str, Any]]] = mapped_column(PGJSONB, nullable=False)
    app_name: Mapped[str] = mapped_column(String, nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(PGJSONB, nullable=False)
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    decision: Mapped[ApprovalDecision | None] = mapped_column(
        Enum(ApprovalDecision, native_enum=False, name="approvaldecision"),
        nullable=True,
    )
    decided_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    decided_via: Mapped[ApprovalDecidedVia | None] = mapped_column(
        Enum(ApprovalDecidedVia, native_enum=False, name="approvaldecidedvia"),
        nullable=True,
    )
    # The Auto Approve Model's reason for an AUTO_MODEL decision.
    decision_reason: Mapped[str | None] = mapped_column(String, nullable=True)
    # The old identity row of the target, kept for rollback: written only when
    # a gated_app row with the integration id exists.
    gated_app_id: Mapped[int | None] = mapped_column(
        Integer,
        ForeignKey("gated_app.id", ondelete="SET NULL"),
        nullable=True,
    )
    integration_id: Mapped[int | None] = mapped_column(
        Integer,
        ForeignKey(
            "integration.id",
            ondelete="SET NULL",
            name="fk_action_approval_integration_id",
        ),
        nullable=True,
    )
    integration: Mapped["Integration | None"] = relationship("Integration")


class ScheduledTask(Base):
    """A user-defined recurring prompt + schedule.

    Each fire runs the prompt in a new hidden chat and records a
    `ScheduledTaskRun` row that links the chat. Soft-deleted tasks
    are excluded from dispatch but retained so users can still open past
    runs.
    """

    __tablename__ = "scheduled_task"

    id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), primary_key=True, default=uuid4
    )
    user_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("user.id", ondelete="CASCADE"),
        nullable=False,
    )
    name: Mapped[str] = mapped_column(String, nullable=False)
    prompt: Mapped[str] = mapped_column(Text, nullable=False)
    # What the owner picked with `/` in the prompt. Each run sends them with
    # the prompt, as a chat message does.
    mentions: Mapped[list[PromptMention]] = mapped_column(
        PydanticListType(PromptMention),
        default=list,
        server_default=text("'[]'::jsonb"),
    )

    # RFC 5545 recurrence: a DTSTART line with a local time in `timezone`
    # and no TZID, then one or more RRULE lines that form one set.
    rrule: Mapped[str] = mapped_column(Text, nullable=False)
    # IANA name. The rule runs on the local clock of this zone; a pure MINUTELY
    # or HOURLY interval counts elapsed time, so the zone does not move it.
    timezone: Mapped[str] = mapped_column(String, nullable=False, server_default="UTC")
    # UI hint for which editor mode produced this schedule; the rule is the
    # source of truth for execution.
    editor_mode: Mapped[str] = mapped_column(String, nullable=False)

    status: Mapped[ScheduledTaskStatus] = mapped_column(
        Enum(ScheduledTaskStatus, native_enum=False, name="scheduledtaskstatus"),
        nullable=False,
        default=ScheduledTaskStatus.ACTIVE,
        server_default="ACTIVE",
    )
    # The dispatcher's only read field. NULL when paused or completed;
    # recomputed on every fire and every schedule edit. Stored UTC.
    next_run_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    deleted: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    # The hosted page that the task refreshes (HostedPage.artifact_id). NULL:
    # it names none. No foreign key: the id stays when the page is gone, and
    # the task then pauses and cannot run.
    page_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), nullable=True)

    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    # Relationships
    user: Mapped[User] = relationship("User", foreign_keys=[user_id])
    runs: Mapped[list["ScheduledTaskRun"]] = relationship(
        "ScheduledTaskRun",
        back_populates="task",
        cascade="all, delete-orphan",
    )
    __table_args__ = (
        # Dispatcher hot path: WHERE status='active' AND deleted=false
        #                       AND next_run_at <= now() ORDER BY next_run_at
        Index("ix_scheduled_task_dispatch", "status", "deleted", "next_run_at"),
        # User-scoped list query, newest first.
        Index("ix_scheduled_task_user_created", "user_id", desc("created_at")),
    )


class ScheduledTaskRun(Base):
    """One firing of a ScheduledTask.

    `chat_session_id` is set in the commit that creates the run's chat and
    makes the run RUNNING. It also marks that chat as hidden from history.
    """

    __tablename__ = "scheduled_task_run"

    id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), primary_key=True, default=uuid4
    )
    task_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("scheduled_task.id", ondelete="CASCADE"),
        nullable=False,
    )
    # No foreign key: adding one would lock chat_session. A hard-deleted chat
    # leaves the id, and the dispatcher cancels a run whose chat is gone.
    chat_session_id: Mapped[UUID | None] = mapped_column(
        PGUUID(as_uuid=True), nullable=True
    )

    status: Mapped[ScheduledTaskRunStatus] = mapped_column(
        Enum(
            ScheduledTaskRunStatus,
            native_enum=False,
            name="scheduledtaskrunstatus",
        ),
        nullable=False,
        default=ScheduledTaskRunStatus.QUEUED,
        server_default="QUEUED",
    )
    trigger_source: Mapped[ScheduledTaskTriggerSource] = mapped_column(
        Enum(
            ScheduledTaskTriggerSource,
            native_enum=False,
            name="scheduledtasktriggersource",
        ),
        nullable=False,
    )

    # Populated when the dispatcher writes a `skipped` row because a prior
    # run was still in flight, or by the stuck-run sweeper for stuck rows.
    skip_reason: Mapped[str | None] = mapped_column(String, nullable=True)
    # On `failed`: short classifier (e.g. "executor_crash", "budget",
    # "stuck"). Full traceback / message lives in error_detail.
    error_class: Mapped[str | None] = mapped_column(String, nullable=True)
    error_detail: Mapped[str | None] = mapped_column(Text, nullable=True)
    # The integrations that a run which failed as needing an integration
    # waits for: the run continues once each of them works for the owner.
    # NULL for each other run.
    missing_integration_ids: Mapped[list[int] | None] = mapped_column(
        PGJSONB(none_as_null=True), nullable=True
    )

    started_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    finished_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # ~120-char snippet of the final agent message, surfaced in the run
    # history table.
    summary: Mapped[str | None] = mapped_column(String, nullable=True)
    # Advances each time the run reaches a status with results to review.
    version: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    # Highest version opened by the task owner.
    viewed_revision: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # The page that the run refreshes: the page that its task named when the
    # run started, with no foreign key as there. NULL: the task named none,
    # so the run has no page to update.
    page_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), nullable=True)
    # The version of that page that the run published. NULL: the run
    # published none.
    published_page_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # The revision of the last write that the run made to the saved data of
    # that page. NULL: none. A run with a page is a success with either one.
    page_data_revision: Mapped[int | None] = mapped_column(BigInteger, nullable=True)

    # Relationships
    task: Mapped[ScheduledTask] = relationship("ScheduledTask", back_populates="runs")

    __table_args__ = (
        Index(
            "ix_scheduled_task_run_task_started",
            "task_id",
            desc("started_at"),
        ),
        Index("ix_scheduled_task_run_status", "status"),
        Index("ix_scheduled_task_run_chat_session", "chat_session_id"),
    )


"""
SCIM 2.0 Provisioning Models (Enterprise Edition only)
Used for automated user/group provisioning from identity providers (Okta, Azure AD).
"""


class ScimToken(Base):
    """Bearer tokens for IdP SCIM authentication."""

    __tablename__ = "scim_token"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String, nullable=False)
    hashed_token: Mapped[str] = mapped_column(
        String(64), unique=True, nullable=False
    )  # SHA256 = 64 hex chars
    token_display: Mapped[str] = mapped_column(
        String, nullable=False
    )  # Last 4 chars for UI identification

    created_by_id: Mapped[UUID] = mapped_column(
        ForeignKey("user.id", ondelete="CASCADE"), nullable=False
    )

    is_active: Mapped[bool] = mapped_column(
        Boolean, server_default=text("true"), nullable=False
    )
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    last_used_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    created_by: Mapped[User] = relationship("User", foreign_keys=[created_by_id])


class ScimUserMapping(Base):
    """Maps SCIM externalId from the IdP to an Onyx User."""

    __tablename__ = "scim_user_mapping"
    __table_args__ = (
        Index(
            "uq_scim_user_mapping_scim_username_lower",
            text("lower(scim_username)"),
            unique=True,
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    external_id: Mapped[str | None] = mapped_column(
        String, unique=True, index=True, nullable=True
    )
    user_id: Mapped[UUID] = mapped_column(
        ForeignKey("user.id", ondelete="CASCADE"), unique=True, nullable=False
    )
    scim_username: Mapped[str | None] = mapped_column(String, nullable=True)
    department: Mapped[str | None] = mapped_column(String, nullable=True)
    manager: Mapped[str | None] = mapped_column(String, nullable=True)
    given_name: Mapped[str | None] = mapped_column(String, nullable=True)
    family_name: Mapped[str | None] = mapped_column(String, nullable=True)
    scim_emails_json: Mapped[str | None] = mapped_column(Text, nullable=True)

    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    user: Mapped[User] = relationship("User", foreign_keys=[user_id])


class ScimGroupMapping(Base):
    """Maps SCIM externalId from the IdP to an Onyx UserGroup."""

    __tablename__ = "scim_group_mapping"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    external_id: Mapped[str] = mapped_column(String, unique=True, index=True)
    user_group_id: Mapped[int] = mapped_column(
        ForeignKey("user_group.id", ondelete="CASCADE"), unique=True, nullable=False
    )

    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    user_group: Mapped[UserGroup] = relationship(
        "UserGroup", foreign_keys=[user_group_id]
    )


class CodeInterpreterServer(Base):
    """The removed Code Interpreter service's on/off switch. Nothing reads it;
    the table stays so that old pods of a rolling deploy keep working."""

    __tablename__ = "code_interpreter_server"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    server_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)


class CacheStore(Base):
    """Key-value cache table used by ``PostgresCacheBackend``.

    Replaces Redis for simple KV caching, locks, and list operations
    when ``CACHE_BACKEND=postgres`` (NO_VECTOR_DB deployments).

    Intentionally separate from ``KVStore``:
    - Stores raw bytes (LargeBinary) vs JSONB, matching Redis semantics.
    - Has ``expires_at`` for TTL; rows are periodically garbage-collected.
    - Holds ephemeral data (tokens, stop signals, lock state) not
      persistent application config, so cleanup can be aggressive.
    """

    __tablename__ = "cache_store"

    key: Mapped[str] = mapped_column(String, primary_key=True)
    value: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    expires_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class Hook(Base):
    """Pairs a HookPoint with a customer-provided API endpoint.

    At most one non-deleted Hook per HookPoint is allowed, enforced by a
    partial unique index on (hook_point) where deleted=false.
    """

    __tablename__ = "hook"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String, nullable=False)
    hook_point: Mapped[HookPoint] = mapped_column(
        Enum(HookPoint, native_enum=False), nullable=False
    )
    endpoint_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    api_key: Mapped[SensitiveValue[str] | None] = mapped_column(
        EncryptedString(), nullable=True
    )
    is_reachable: Mapped[bool | None] = mapped_column(
        Boolean, nullable=True, default=None
    )  # null = never validated, true = last check passed, false = last check failed
    fail_strategy: Mapped[HookFailStrategy] = mapped_column(
        Enum(HookFailStrategy, native_enum=False),
        nullable=False,
        default=HookFailStrategy.HARD,
    )
    timeout_seconds: Mapped[float] = mapped_column(Float, nullable=False, default=30.0)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    deleted: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    creator_id: Mapped[UUID | None] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("user.id", ondelete="SET NULL"),
        nullable=True,
    )
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    creator: Mapped["User | None"] = relationship("User", foreign_keys=[creator_id])
    execution_logs: Mapped[list["HookExecutionLog"]] = relationship(
        "HookExecutionLog", back_populates="hook", cascade="all, delete-orphan"
    )

    __table_args__ = (
        Index(
            "ix_hook_one_non_deleted_per_point",
            "hook_point",
            unique=True,
            postgresql_where=(deleted == False),  # noqa: E712
        ),
    )


class HookExecutionLog(Base):
    """Records hook executions for health monitoring and debugging.

    Currently only failures are logged; the is_success column exists so
    success logging can be added later without a schema change.
    Retention: rows older than 30 days are deleted by a nightly Celery task.
    """

    __tablename__ = "hook_execution_log"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    hook_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("hook.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    is_success: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    status_code: Mapped[int | None] = mapped_column(Integer, nullable=True)
    duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False, index=True
    )

    hook: Mapped["Hook"] = relationship("Hook", back_populates="execution_logs")


class GatedApp(Base):
    """An old table of the approval pipeline: one row for each MCP server.
    No runtime code reads it; the ``gated_app_id`` columns of the approval
    rows still reference it."""

    __tablename__ = "gated_app"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    mcp_server_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("mcp_server.id", ondelete="CASCADE"),
        nullable=False,
    )

    users_can_manage_policies: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true"
    )

    # Constraints are named to match the live schema created by the migration.
    __table_args__ = (
        UniqueConstraint("mcp_server_id", name="uq_gated_app_mcp_server"),
    )


class SSOProvider(Base):
    """A configured SSO identity provider. Providers are rows, not startup
    wiring: login routes resolve the row at request time, so adding or editing
    one requires no restart. Fields common to every auth method are columns. The
    protocol-specific settings live in the encrypted `config` blob, validated
    per provider_type on write."""

    __tablename__ = "sso_provider"

    id: Mapped[int] = mapped_column(primary_key=True)
    # URL path segment for the login routes and the oauth_name stored on
    # linked login accounts. Renaming a provider orphans those links.
    name: Mapped[str] = mapped_column(String, unique=True, nullable=False)
    display_name: Mapped[str] = mapped_column(String, nullable=False)
    provider_type: Mapped[SSOProviderType] = mapped_column(
        Enum(SSOProviderType, native_enum=False), nullable=False
    )
    # Protocol-specific settings: OAuth client creds + discovery URL for
    # GOOGLE/OIDC, or IdP metadata for SAML. Encrypted at rest, validated
    # against provider_type on write.
    config: Mapped[SensitiveValue[dict[str, Any]] | None] = mapped_column(
        EncryptedJson(), nullable=False
    )
    # Email domains admitted through this provider's login, lowercased
    allowed_email_domains: Mapped[list[str]] = mapped_column(
        postgresql.ARRAY(String), nullable=False, default=list
    )
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    time_created: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    time_updated: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )


class ConnectorEventInbox(Base):
    """One document change pushed by an event source.

    The webhook server writes it; a docfetching run claims it. It completes
    only once the claiming index attempt succeeds.
    """

    __tablename__ = "connector_event_inbox"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)

    connector_credential_pair_id: Mapped[int] = mapped_column(
        ForeignKey("connector_credential_pair.id", ondelete="CASCADE"),
        nullable=False,
    )
    # Denormalised from the pair's connector to route a row without a join.
    source: Mapped[DocumentSource] = mapped_column(
        Enum(DocumentSource, native_enum=False), nullable=False
    )

    document_id: Mapped[str] = mapped_column(String, nullable=False)
    event_type: Mapped[ConnectorEventType] = mapped_column(
        Enum(ConnectorEventType, native_enum=False, name="connectoreventtype"),
        nullable=False,
    )
    # Unique per pair, so a redelivered webhook writes nothing.
    event_key: Mapped[str] = mapped_column(String, nullable=False)

    # NULL on a delete. RESTRICT so file store cleanup cannot strand a row.
    file_id: Mapped[str | None] = mapped_column(
        ForeignKey("file_record.file_id", ondelete="RESTRICT"), nullable=True
    )
    # Never the document body; that is in the file store.
    payload: Mapped[JSON_ro] = mapped_column(postgresql.JSONB(), nullable=True)

    status: Mapped[ConnectorEventStatus] = mapped_column(
        Enum(ConnectorEventStatus, native_enum=False, name="connectoreventstatus"),
        nullable=False,
        default=ConnectorEventStatus.PENDING,
        # A non-native Enum column stores the member name.
        server_default=ConnectorEventStatus.PENDING.name,
    )
    index_attempt_id: Mapped[int | None] = mapped_column(
        ForeignKey("index_attempt.id", ondelete="SET NULL"), nullable=True, index=True
    )
    attempt_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    # Claim gate and retry backoff.
    available_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)

    # Orders two events on one document. NULL when the provider sends none;
    # `id` orders them then.
    occurred_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )
    processed_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    cc_pair: Mapped["ConnectorCredentialPair"] = relationship(
        "ConnectorCredentialPair", foreign_keys=[connector_credential_pair_id]
    )

    __table_args__ = (
        UniqueConstraint(
            "connector_credential_pair_id",
            "event_key",
            name="uq_connector_event_inbox_pair_event_key",
        ),
        Index(
            "ix_connector_event_inbox_claim",
            "connector_credential_pair_id",
            "id",
            postgresql_where=text("status = 'PENDING'"),
        ),
        Index(
            "ix_connector_event_inbox_pair_document",
            "connector_credential_pair_id",
            "document_id",
        ),
        Index(
            "ix_connector_event_inbox_pair_status",
            "connector_credential_pair_id",
            "status",
        ),
    )
