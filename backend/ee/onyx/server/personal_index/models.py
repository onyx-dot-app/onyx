"""Request and response models of the personal index routes."""

from datetime import datetime, timedelta
from enum import Enum
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from onyx.configs.constants import PERSONAL_INDEX_DEFAULT_PRUNE_FREQ_S, DocumentSource
from onyx.connectors.capability_checks.findings_setting import (
    hide_findings_if_disabled,
)
from onyx.connectors.edit_plan.constants import EDIT_PLAN_TTL_SECONDS
from onyx.connectors.edit_plan.models import (
    EditPlan,
    EditPlanChoices,
    EditStep,
    ProposedTemplateState,
    StoredTemplateEditPlan,
    TemplateChildValidation,
)
from onyx.connectors.models import InputType
from onyx.db.enums import ConnectorCredentialPairStatus
from onyx.oauth.models import SafeOAuthReturnPath


class TemplateCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    source: DocumentSource
    input_type: InputType
    connector_specific_config: dict[str, Any]
    integration_id: int
    refresh_freq: int | None = None
    prune_freq: int | None = PERSONAL_INDEX_DEFAULT_PRUNE_FREQ_S
    indexing_start: datetime | None = None
    connect_public: bool = False
    # Groups whose members may connect when connect_public is false. This is
    # not read access: each user reads only their own documents.
    connect_group_ids: list[int] = []
    connect_enabled: bool = True
    # Stack B: an admin credential of the same source that fetches each
    # document's content one time (the content pair). Each user's pair then
    # lists only document IDs with the user's own sign-in. Fixed at creation.
    content_credential_id: int | None = None
    # Seconds between the listings of a user pair when the template has a
    # content credential. None: one day.
    relist_freq: int | None = None


class ConnectSettingsUpdateRequest(BaseModel):
    """None keeps the current value."""

    model_config = ConfigDict(extra="forbid")

    connect_enabled: bool | None = None
    connect_public: bool | None = None
    connect_group_ids: list[int] | None = None


class TemplateSummary(BaseModel):
    connector_id: int
    name: str
    source: DocumentSource
    integration_id: int
    connect_enabled: bool
    # Live user pairs (not DELETING).
    connected_count: int
    # Live user pairs that are INVALID or in a repeated error state.
    error_count: int
    # Stack B: the template has an admin content pair.
    has_content_pair: bool


class TemplateChild(BaseModel):
    cc_pair_id: int
    user_email: str | None
    status: ConnectorCredentialPairStatus
    last_successful_index_time: datetime | None
    docs_indexed: int
    in_repeated_error_state: bool


class TemplateContentPair(BaseModel):
    """The template's content pair: it fetches content with the admin
    credential and grants no one."""

    cc_pair_id: int
    credential_id: int
    status: ConnectorCredentialPairStatus
    last_successful_index_time: datetime | None
    docs_indexed: int
    in_repeated_error_state: bool


class TemplateDetail(TemplateSummary):
    input_type: InputType
    connector_specific_config: dict[str, Any]
    refresh_freq: int | None
    prune_freq: int | None
    check_freq: int | None
    indexing_start: datetime | None
    connect_public: bool
    connect_group_ids: list[int]
    # Set when an admin deleted the template and its user pairs are being
    # deleted.
    deleting_at: datetime | None
    # Stack B. None when the template has no content credential.
    relist_freq: int | None
    content_pair: TemplateContentPair | None
    # Every user pair, DELETING ones too.
    children: list[TemplateChild]


class TemplateEditProposal(ProposedTemplateState):
    """The full proposed state of the template. Source and input type cannot
    change; a template has no admin credential and a fixed access type."""

    model_config = ConfigDict(extra="forbid")


class TemplateEditPlanResponse(BaseModel):
    plan_id: UUID
    connector_id: int
    created_at: datetime
    expires_at: datetime
    proposed: ProposedTemplateState
    plan: EditPlan
    # The validation on each sampled user pair. ``plan.validation`` shows a
    # passing one when any passes.
    child_validations: list[TemplateChildValidation]
    validation_blocks_apply: bool

    @classmethod
    def from_stored(cls, stored: StoredTemplateEditPlan) -> "TemplateEditPlanResponse":
        # A copy: hiding findings must not change the caller's stored plan.
        plan = stored.plan.model_copy(deep=True)
        if plan.validation is not None:
            hide_findings_if_disabled(plan.validation.check_results)
        child_validations = [
            child.model_copy(deep=True) for child in stored.child_validations
        ]
        for child in child_validations:
            hide_findings_if_disabled(child.validation.check_results)
        return cls(
            plan_id=stored.plan_id,
            connector_id=stored.connector_id,
            created_at=stored.created_at,
            expires_at=stored.created_at + timedelta(seconds=EDIT_PLAN_TTL_SECONDS),
            proposed=stored.proposed,
            plan=plan,
            child_validations=child_validations,
            validation_blocks_apply=stored.validation_blocks_apply,
        )


class TemplateEditApplyRequest(EditPlanChoices):
    model_config = ConfigDict(extra="forbid")

    plan_id: UUID


class TemplateEditApplyResponse(BaseModel):
    connector_id: int
    plan_id: UUID
    # The steps requested on each user pair, in apply order.
    steps: list[EditStep]
    cc_pair_ids: list[int]
    # User pairs whose capability checks run in the background.
    background_check_cc_pair_ids: list[int]
    reactivated_cc_pair_ids: list[int]


class MemberTemplateState(str, Enum):
    NOT_CONNECTED = "not_connected"
    # The user pair exists and has no successful attempt yet.
    INDEXING = "indexing"
    CONNECTED = "connected"
    # The connection needs a reconnect, the credential lost its link, or the
    # pair has a credential error.
    NEEDS_RECONNECT = "needs_reconnect"


class MemberTemplate(BaseModel):
    connector_id: int
    name: str
    source: DocumentSource
    integration_id: int
    integration_name: str
    state: MemberTemplateState
    cc_pair_id: int | None
    docs_indexed: int
    hidden_from_chat: bool
    # "Connected as alice@example.com" when known. Integration connections
    # store no account name yet, so it is None in v1.
    account_label: str | None = None


class ConnectTemplateRequest(BaseModel):
    return_path: SafeOAuthReturnPath | None = None


class ConnectTemplateResponse(BaseModel):
    state: Literal["connected", "sign_in_required"]
    cc_pair_id: int | None = None
    authorization_url: str | None = None


class HiddenFromChatRequest(BaseModel):
    hidden: bool
