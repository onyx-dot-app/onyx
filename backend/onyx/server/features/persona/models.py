from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from onyx.configs.constants import DocumentSource
from onyx.db.enums import (
    HierarchyNodeType,
    PersonaAccessLevel,
    PersonaSharePermission,
    PersonaSharingStatus,
    PluginInstallationPolicy,
)
from onyx.db.models import (
    Document,
    HierarchyNode,
    Persona,
    PersonaLabel,
    StarterMessage,
)
from onyx.db.persona_sharing import derive_persona_sharing_status
from onyx.integrations.models import (
    PersonaIntegrationLink,
    PersonaIntegrationSnapshot,
)
from onyx.server.features.document_set.models import DocumentSetSummary
from onyx.server.features.tool.models import ToolSnapshot
from onyx.server.features.tool.tool_visibility import should_expose_tool_to_fe
from onyx.server.models import MinimalUserSnapshot
from onyx.utils.logger import setup_logger

logger = setup_logger()


class PersonaUserShare(BaseModel):
    user: MinimalUserSnapshot
    permission: PersonaSharePermission


class PersonaGroupShare(BaseModel):
    group_id: int
    group_name: str
    permission: PersonaSharePermission
    # Null: the group gets the agent's organization setting.
    installation_policy: PluginInstallationPolicy | None = None


class PersonaOwnerGroupSnapshot(BaseModel):
    id: int
    name: str


def _user_shares_from_model(persona: Persona) -> list[PersonaUserShare]:
    return [
        PersonaUserShare(
            user=MinimalUserSnapshot.from_user_model(share.user),
            permission=share.permission,
        )
        for share in persona.user_shares
        if share.user is not None
    ]


def _group_shares_from_model(persona: Persona) -> list[PersonaGroupShare]:
    return [
        PersonaGroupShare(
            group_id=share.user_group_id,
            group_name=share.user_group.name,
            permission=share.permission,
            installation_policy=share.installation_policy,
        )
        for share in persona.group_shares
        if share.user_group is not None
    ]


def _owner_group_from_model(persona: Persona) -> PersonaOwnerGroupSnapshot | None:
    if persona.owner_group is None:
        return None
    return PersonaOwnerGroupSnapshot(
        id=persona.owner_group.id, name=persona.owner_group.name
    )


class HierarchyNodeSnapshot(BaseModel):
    """Minimal representation of a hierarchy node for persona responses."""

    id: int
    raw_node_id: str
    display_name: str
    link: str | None
    source: DocumentSource
    node_type: HierarchyNodeType

    @classmethod
    def from_model(cls, node: HierarchyNode) -> "HierarchyNodeSnapshot":
        return HierarchyNodeSnapshot(
            id=node.id,
            raw_node_id=node.raw_node_id,
            display_name=node.display_name,
            link=node.link,
            source=node.source,
            node_type=node.node_type,
        )


class AttachedDocumentSnapshot(BaseModel):
    """Minimal representation of an attached document for persona responses."""

    id: str
    title: str
    link: str | None
    parent_id: int | None
    last_modified: datetime | None
    last_synced: datetime | None
    source: DocumentSource | None

    @classmethod
    def from_model(cls, doc: Document) -> "AttachedDocumentSnapshot":
        return AttachedDocumentSnapshot(
            id=doc.id,
            title=doc.semantic_id,
            link=doc.link,
            parent_id=doc.parent_hierarchy_node_id,
            last_modified=doc.doc_updated_at,
            last_synced=doc.last_synced,
            source=(
                doc.parent_hierarchy_node.source if doc.parent_hierarchy_node else None
            ),  # TODO(evan) we really should just store this in the document table directly
        )


class PromptSnapshot(BaseModel):
    id: int
    name: str
    description: str
    system_prompt: str
    task_prompt: str
    datetime_aware: bool

    @classmethod
    def from_model(cls, persona: Persona) -> "PromptSnapshot":
        """Create PromptSnapshot from persona's embedded prompt fields"""
        if persona.deleted:
            raise ValueError("Persona has been deleted")

        return PromptSnapshot(
            id=persona.id,
            name=persona.name,
            description=persona.description,
            system_prompt=persona.system_prompt or "",
            task_prompt=persona.task_prompt or "",
            datetime_aware=persona.datetime_aware,
        )


class PersonaUpsertRequest(BaseModel):
    name: str
    description: str
    document_set_ids: list[int]
    # None leaves the stored value/shares unchanged — sharing is managed by
    # the share endpoint, so form saves must not clobber it with stale state
    is_public: bool | None = None
    default_model_configuration_id: int | None = None
    starter_messages: list[StarterMessage] | None = None
    users: list[UUID] | None = None
    groups: list[int] | None = None
    # None keeps the stored tools, without checking that each is still
    # available, so a change of other fields never fails on a tool that an
    # admin turned off since.
    tool_ids: list[int] | None = None
    # The integrations of the agent with their action settings. None keeps
    # the current links, except the links of integrations that have an
    # OpenAPI tool or an old MCP tool: tool_ids replaces those, so a link that
    # tool_ids does not select is removed.
    integrations: list[PersonaIntegrationLink] | None = None
    remove_image: bool | None = None
    uploaded_image_id: str | None = None
    icon_name: str | None = None
    search_start_date: datetime | None = None
    label_ids: list[int] | None = None
    display_priority: int | None = None
    user_file_ids: list[str] | None = None
    # Hierarchy nodes (folders, spaces, channels) attached for scoped search.
    # None leaves the stored attachments alone; [] clears them. Without this a
    # client updating any other field had to read both lists back and resend
    # them, which reverts an attachment added in between.
    hierarchy_node_ids: list[int] | None = None
    # Individual documents attached for scoped search; same None semantics
    document_ids: list[str] | None = None

    # None keeps the stored prompt; a new agent gets an empty one.
    system_prompt: str | None
    replace_base_system_prompt: bool = False
    task_prompt: str | None
    datetime_aware: bool
    # None keeps the stored value.
    allow_delegation: bool | None = None

    @field_validator("integrations")
    @classmethod
    def _one_link_for_each_integration(
        cls, value: list[PersonaIntegrationLink] | None
    ) -> list[PersonaIntegrationLink] | None:
        if value is not None:
            ids = [link.integration_id for link in value]
            if len(ids) != len(set(ids)):
                raise ValueError("Each integration can appear only one time.")
        return value


class PersonaPatchRequest(BaseModel):
    """A change to some fields of an agent. A field that the request does not
    send keeps its stored value, also one that the sender cannot read, such
    as a model the sender cannot use. Only the model, the knowledge cutoff
    date, the conversation starters and the avatar can be sent as null, which
    clears them."""

    name: str | None = None
    description: str | None = None
    system_prompt: str | None = None
    task_prompt: str | None = None
    replace_base_system_prompt: bool | None = None
    starter_messages: list[StarterMessage] | None = None
    default_model_configuration_id: int | None = None
    search_start_date: datetime | None = None
    allow_delegation: bool | None = None
    document_set_ids: list[int] | None = None
    user_file_ids: list[str] | None = None
    hierarchy_node_ids: list[int] | None = None
    document_ids: list[str] | None = None
    # Changes to the stored built-in tools and integration links, not lists
    # to store: a save changes only the tools and the links that the sender
    # changed, so it does not undo another editor's change to the others.
    add_tool_ids: list[int] | None = None
    remove_tool_ids: list[int] | None = None
    # Links that the sender added or changed; the other stored links stay.
    set_integrations: list[PersonaIntegrationLink] | None = None
    remove_integration_ids: list[int] | None = None
    label_ids: list[int] | None = None
    uploaded_image_id: str | None = None
    icon_name: str | None = None

    @model_validator(mode="before")
    @classmethod
    def _null_only_for_clearable_fields(cls, data: object) -> object:
        if isinstance(data, dict):
            nulls = sorted(
                str(key)
                for key, value in data.items()
                if value is None and key not in _CLEARABLE_PATCH_FIELDS
            )
            if nulls:
                raise ValueError(f"These fields cannot be null: {', '.join(nulls)}.")
        return data


_CLEARABLE_PATCH_FIELDS = frozenset(
    {
        "default_model_configuration_id",
        "search_start_date",
        "starter_messages",
        "uploaded_image_id",
        "icon_name",
    }
)


class MinimalPersonaSnapshot(BaseModel):
    """Minimal persona model optimized for ChatPage.tsx - only includes fields actually used"""

    id: int
    name: str
    description: str
    tools: list[ToolSnapshot]
    starter_messages: list[StarterMessage] | None

    # only show document sets in the UI that the assistant has access to
    document_sets: list[DocumentSetSummary]
    hierarchy_node_count: int
    attached_document_count: int
    knowledge_sources: list[DocumentSource]
    default_model_configuration_id: int | None

    uploaded_image_id: str | None
    icon_name: str | None

    is_public: bool
    # Always true, for the CLI and Terraform versions that read it: Onyx no
    # longer unlists agents.
    is_listed: Literal[True] = Field(
        default=True,
        deprecated="Onyx no longer unlists agents; this is always true.",
    )
    display_priority: int | None
    installation_policy: PluginInstallationPolicy
    builtin_persona: bool

    labels: list["PersonaLabelSnapshot"]

    owner: MinimalUserSnapshot | None
    owner_group: PersonaOwnerGroupSnapshot | None
    user_permission: PersonaAccessLevel | None = None
    # Whether a user or group share, or an owner group, gives other people
    # the agent (`derive_persona_sharing_status`). Only the owner and editors
    # see it, since who an agent is shared with is theirs to know; None for
    # everyone else.
    is_shared: bool | None = None
    # Per-action affordance map for the requesting user; empty on paths that don't
    # stamp it (fail-closed on the client). List endpoints stamp it so each card
    # doesn't refetch the full agent just to gate its icons.
    permissions: dict[str, bool] = Field(default_factory=dict)

    @classmethod
    def from_model(
        cls,
        persona: Persona,
        user_permission: PersonaAccessLevel | None = None,
        # Fail closed: the owner email is PII and is only included when a caller
        # explicitly opts in (owner / admin paths). See the DB-layer callers.
        include_owner_email: bool = False,
    ) -> "MinimalPersonaSnapshot":
        sources: set[DocumentSource] = set()

        for doc_set in persona.document_sets:
            for cc_pair in doc_set.connector_credential_pairs:
                sources.add(cc_pair.connector.source)
            for fed_ds in doc_set.federated_connectors:
                non_fed = fed_ds.federated_connector.source.to_non_federated_source()
                if non_fed is not None:
                    sources.add(non_fed)

        for node in persona.hierarchy_nodes:
            sources.add(node.source)

        for doc in persona.attached_documents:
            if doc.parent_hierarchy_node:
                sources.add(doc.parent_hierarchy_node.source)

        if persona.user_files:
            sources.add(DocumentSource.USER_FILE)

        return MinimalPersonaSnapshot(
            id=persona.id,
            name=persona.name,
            description=persona.description,
            tools=[
                ToolSnapshot.from_model(tool, with_headers=False)
                for tool in persona.tools
                if should_expose_tool_to_fe(tool)
            ],
            starter_messages=persona.starter_messages,
            document_sets=[
                DocumentSetSummary.from_model(document_set)
                for document_set in persona.document_sets
            ],
            hierarchy_node_count=len(persona.hierarchy_nodes),
            attached_document_count=len(persona.attached_documents),
            knowledge_sources=list(sources),
            default_model_configuration_id=persona.default_model_configuration_id,
            uploaded_image_id=persona.uploaded_image_id,
            icon_name=persona.icon_name,
            is_public=persona.is_public,
            is_shared=(
                bool(
                    persona.user_shares
                    or persona.group_shares
                    or persona.owner_group_id is not None
                )
                if user_permission
                in (PersonaAccessLevel.OWNER, PersonaAccessLevel.EDITOR)
                else None
            ),
            display_priority=persona.display_priority,
            installation_policy=persona.installation_policy,
            builtin_persona=persona.builtin_persona,
            labels=[PersonaLabelSnapshot.from_model(label) for label in persona.labels],
            owner=(
                # Owner email is PII: keep the id (needed for ownership/creator
                # filtering) but blank the email for non-owner/non-admin callers.
                MinimalUserSnapshot(
                    id=persona.user.id,
                    email=persona.user.email if include_owner_email else "",
                )
                if persona.user
                else None
            ),
            owner_group=_owner_group_from_model(persona),
            user_permission=user_permission,
        )


class AdminAgentListItem(BaseModel):
    """One row of the admin agent list and its pickers. The admin list holds
    every agent, so this has no people, prompts, tools or knowledge."""

    id: int
    name: str
    description: str
    is_public: bool
    installation_policy: PluginInstallationPolicy
    builtin_persona: bool
    display_priority: int | None
    uploaded_image_id: str | None
    icon_name: str | None
    owner: MinimalUserSnapshot | None
    owner_group: PersonaOwnerGroupSnapshot | None
    groups: list[int]
    sharing_status: PersonaSharingStatus
    permissions: dict[str, bool] = Field(default_factory=dict)

    @classmethod
    def from_model(
        cls, persona: Persona, sharing_status: PersonaSharingStatus
    ) -> "AdminAgentListItem":
        return cls(
            id=persona.id,
            name=persona.name,
            description=persona.description,
            is_public=persona.is_public,
            installation_policy=persona.installation_policy,
            builtin_persona=persona.builtin_persona,
            display_priority=persona.display_priority,
            uploaded_image_id=persona.uploaded_image_id,
            icon_name=persona.icon_name,
            owner=(
                MinimalUserSnapshot(id=persona.user.id, email=persona.user.email)
                if persona.user
                else None
            ),
            owner_group=_owner_group_from_model(persona),
            groups=[group.id for group in persona.groups],
            sharing_status=sharing_status,
        )


class PersonaSnapshot(BaseModel):
    id: int
    name: str
    description: str
    is_public: bool
    # Always true, for the CLI and Terraform versions that read it: Onyx no
    # longer unlists agents.
    is_listed: Literal[True] = Field(
        default=True,
        deprecated="Onyx no longer unlists agents; this is always true.",
    )
    uploaded_image_id: str | None
    icon_name: str | None
    user_file_ids: list[str]
    display_priority: int | None
    installation_policy: PluginInstallationPolicy
    builtin_persona: bool
    starter_messages: list[StarterMessage] | None
    tools: list[ToolSnapshot]
    labels: list["PersonaLabelSnapshot"]
    owner: MinimalUserSnapshot | None
    owner_group: PersonaOwnerGroupSnapshot | None
    users: list[MinimalUserSnapshot]
    groups: list[int]
    user_shares: list[PersonaUserShare]
    group_shares: list[PersonaGroupShare]
    public_permission: PersonaSharePermission
    sharing_status: PersonaSharingStatus
    document_sets: list[DocumentSetSummary]
    default_model_configuration_id: int | None = None
    hierarchy_nodes: list[HierarchyNodeSnapshot] = Field(default_factory=list)
    attached_documents: list[AttachedDocumentSnapshot] = Field(default_factory=list)
    # Per-action affordance map for the requesting user, stamped by the endpoint. Empty
    # where unstamped, so the client fails closed. Inherited by FullPersonaSnapshot.
    permissions: dict[str, bool] = Field(default_factory=dict)

    system_prompt: str | None = None
    replace_base_system_prompt: bool = False
    task_prompt: str | None = None
    datetime_aware: bool = True
    allow_delegation: bool = False

    @classmethod
    def from_model(cls, persona: Persona) -> "PersonaSnapshot":
        return PersonaSnapshot(
            id=persona.id,
            name=persona.name,
            description=persona.description,
            is_public=persona.is_public,
            uploaded_image_id=persona.uploaded_image_id,
            icon_name=persona.icon_name,
            user_file_ids=[str(file.id) for file in persona.user_files],
            display_priority=persona.display_priority,
            installation_policy=persona.installation_policy,
            builtin_persona=persona.builtin_persona,
            starter_messages=persona.starter_messages,
            tools=[
                ToolSnapshot.from_model(tool, with_headers=False)
                for tool in persona.tools
                if should_expose_tool_to_fe(tool)
            ],
            labels=[PersonaLabelSnapshot.from_model(label) for label in persona.labels],
            hierarchy_nodes=[
                HierarchyNodeSnapshot.from_model(node)
                for node in persona.hierarchy_nodes
            ],
            attached_documents=[
                AttachedDocumentSnapshot.from_model(doc)
                for doc in persona.attached_documents
            ],
            owner=(
                MinimalUserSnapshot.from_user_model(persona.user)
                if persona.user
                else None
            ),
            owner_group=_owner_group_from_model(persona),
            users=[MinimalUserSnapshot.from_user_model(user) for user in persona.users],
            groups=[user_group.id for user_group in persona.groups],
            user_shares=_user_shares_from_model(persona),
            group_shares=_group_shares_from_model(persona),
            public_permission=persona.public_permission,
            sharing_status=derive_persona_sharing_status(persona),
            document_sets=[
                DocumentSetSummary.from_model(document_set_model)
                for document_set_model in persona.document_sets
            ],
            default_model_configuration_id=persona.default_model_configuration_id,
            system_prompt=persona.system_prompt,
            replace_base_system_prompt=persona.replace_base_system_prompt,
            task_prompt=persona.task_prompt,
            datetime_aware=persona.datetime_aware,
            allow_delegation=persona.allow_delegation,
        )


# Model with full context on persona's internal settings
# This is used for flows which need to know all settings
class FullPersonaSnapshot(PersonaSnapshot):
    search_start_date: datetime | None = None
    integrations: list[PersonaIntegrationSnapshot] = Field(default_factory=list)
    user_permission: PersonaAccessLevel | None = None
    admin_count: int = 0
    ownership_vacant: bool = False

    @classmethod
    def from_model(
        cls, persona: Persona, allow_deleted: bool = False
    ) -> "FullPersonaSnapshot":
        if persona.deleted:
            error_msg = f"Persona with ID {persona.id} has been deleted"
            if not allow_deleted:
                raise ValueError(error_msg)
            else:
                logger.warning(error_msg)

        return FullPersonaSnapshot(
            id=persona.id,
            name=persona.name,
            description=persona.description,
            is_public=persona.is_public,
            uploaded_image_id=persona.uploaded_image_id,
            icon_name=persona.icon_name,
            user_file_ids=[str(file.id) for file in persona.user_files],
            display_priority=persona.display_priority,
            installation_policy=persona.installation_policy,
            builtin_persona=persona.builtin_persona,
            starter_messages=persona.starter_messages,
            users=[MinimalUserSnapshot.from_user_model(user) for user in persona.users],
            groups=[user_group.id for user_group in persona.groups],
            user_shares=_user_shares_from_model(persona),
            group_shares=_group_shares_from_model(persona),
            public_permission=persona.public_permission,
            sharing_status=derive_persona_sharing_status(persona),
            tools=[
                ToolSnapshot.from_model(tool, with_headers=False)
                for tool in persona.tools
                if should_expose_tool_to_fe(tool)
            ],
            labels=[PersonaLabelSnapshot.from_model(label) for label in persona.labels],
            hierarchy_nodes=[
                HierarchyNodeSnapshot.from_model(node)
                for node in persona.hierarchy_nodes
            ],
            attached_documents=[
                AttachedDocumentSnapshot.from_model(doc)
                for doc in persona.attached_documents
            ],
            owner=(
                MinimalUserSnapshot.from_user_model(persona.user)
                if persona.user
                else None
            ),
            owner_group=_owner_group_from_model(persona),
            document_sets=[
                DocumentSetSummary.from_model(document_set_model)
                for document_set_model in persona.document_sets
            ],
            search_start_date=persona.search_start_date,
            default_model_configuration_id=persona.default_model_configuration_id,
            system_prompt=persona.system_prompt,
            replace_base_system_prompt=persona.replace_base_system_prompt,
            task_prompt=persona.task_prompt,
            datetime_aware=persona.datetime_aware,
            allow_delegation=persona.allow_delegation,
        )


class PersonaSharedNotificationData(BaseModel):
    persona_id: int


class PersonaLabelCreate(BaseModel):
    name: str


class PersonaLabelResponse(BaseModel):
    id: int
    name: str

    @classmethod
    def from_model(cls, category: PersonaLabel) -> "PersonaLabelResponse":
        return PersonaLabelResponse(
            id=category.id,
            name=category.name,
        )


class PersonaLabelSnapshot(BaseModel):
    id: int
    name: str

    @classmethod
    def from_model(cls, label: PersonaLabel) -> "PersonaLabelSnapshot":
        return PersonaLabelSnapshot(
            id=label.id,
            name=label.name,
        )


class AgentGroupSetting(BaseModel):
    group_id: int
    # Null removes the group's setting; the group keeps its share.
    installation_policy: PluginInstallationPolicy | None


class AgentInstallationPolicyRequest(BaseModel):
    # Null keeps the organization setting.
    installation_policy: PluginInstallationPolicy | None = None
    group_settings: list[AgentGroupSetting] = []


class AgentPreferenceRequest(BaseModel):
    enabled: bool


class AgentUserState(BaseModel):
    persona_id: int
    installation_policy: PluginInstallationPolicy
    active: bool
    can_toggle: bool


class PersonaUserShareRequest(BaseModel):
    user_id: UUID
    permission: PersonaSharePermission


class PersonaGroupShareRequest(BaseModel):
    group_id: int
    permission: PersonaSharePermission


# One request changes at most this many agents.
AGENT_BULK_MAX = 500


class AgentBulkSharing(BaseModel):
    """An access change for many agents. A missing field leaves it as it is.
    Shares are added, or change the level of an existing share; other shares
    stay. Group install settings are set one agent at a time."""

    model_config = ConfigDict(extra="forbid")

    installation_policy: PluginInstallationPolicy | None = None
    is_public: bool | None = None
    public_permission: PersonaSharePermission | None = None
    user_shares: list[PersonaUserShareRequest] = []
    group_shares: list[PersonaGroupShareRequest] = []


class AgentBulkShareRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    persona_ids: list[int] = Field(min_length=1, max_length=AGENT_BULK_MAX)
    action: Literal["share"]
    sharing: AgentBulkSharing


class AgentBulkActionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    persona_ids: list[int] = Field(min_length=1, max_length=AGENT_BULK_MAX)
    action: Literal["delete"]


class AgentBulkFailure(BaseModel):
    persona_id: int
    detail: str


class AgentBulkResponse(BaseModel):
    succeeded: list[int]
    failed: list[AgentBulkFailure]


class PersonaSeed(PersonaUpsertRequest):
    """An agent in an EE seed file."""

    # The API sets this through its own route; a seed sets it on the row.
    installation_policy: PluginInstallationPolicy | None = None
