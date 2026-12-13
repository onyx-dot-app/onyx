from enum import Enum

from pydantic import BaseModel

from onyx.db.enums import IntegrationKind
from onyx.integrations.connection_models import IntegrationStatus
from onyx.integrations.models import ActionSettings, EffectivePolicy
from onyx.server.features.integrations.models import IntegrationAccess


class TaskActionView(BaseModel):
    id: int
    # The action's name; a label, not an identity.
    key: str
    # False: no listing has confirmed the action lately; a run does not
    # offer it, and the task keeps its setting.
    available: bool
    display_name: str
    description: str | None
    # None: the integration does not say.
    read_only: bool | None
    integration_policy: EffectivePolicy
    # A task Allow keeps the integration policy.
    locked: bool


class TaskIntegrationView(BaseModel):
    id: int
    name: str
    kind: IntegrationKind
    # Always null. Released mobile builds refuse a view without the key
    # (TECH-DEBT.md#app-type-null-in-task-views).
    app_type: None = None
    status: IntegrationStatus
    # What the user gets from the integration, with the reason that every
    # integration surface shows.
    access: IntegrationAccess
    actions: list[TaskActionView]
    enabled: bool
    # The stored settings of the task for the integration; None when not
    # enabled.
    action_settings: ActionSettings | None
    # False: a run does not use the integration now (the owner has no access to it,
    # or Craft cannot run it). The task keeps its settings.
    runnable: bool


class TaskIntegrationProblemKind(str, Enum):
    # A call of the integration makes the run wait for the fix: the owner
    # signs in, or an admin reconnects it or gives access.
    NEEDS_SIGN_IN = "needs_sign_in"
    NEEDS_ADMIN = "needs_admin"
    NO_ACCESS = "no_access"
    # Runs go on without the integration.
    REMOVED = "removed"


class TaskIntegrationProblem(BaseModel):
    integration_id: int | None
    name: str
    kind: TaskIntegrationProblemKind
    # The record of a deleted integration, which the owner removes from the task.
    removed_id: int | None = None
