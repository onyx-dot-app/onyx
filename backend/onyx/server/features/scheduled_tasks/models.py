from pydantic import BaseModel

from onyx.db.enums import ExternalAppType, IntegrationKind
from onyx.integrations.connection_models import IntegrationStatus
from onyx.integrations.models import ActionSettings, EffectivePolicy


class TaskActionView(BaseModel):
    key: str
    display_name: str
    description: str | None
    integration_policy: EffectivePolicy
    locked: bool


class TaskIntegrationView(BaseModel):
    id: int
    name: str
    kind: IntegrationKind
    app_type: ExternalAppType | None
    status: IntegrationStatus
    actions: list[TaskActionView]
    enabled: bool
    action_settings: ActionSettings | None
    # False: a run does not use the integration now (an admin turned it off,
    # or Craft cannot run it). The task keeps its settings.
    runnable: bool
