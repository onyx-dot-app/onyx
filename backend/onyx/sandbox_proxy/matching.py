"""The actions that a proxied sandbox request calls, as the gate and the
approval rows read them."""

from collections.abc import Iterable, Mapping
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

from onyx.db.enums import POLICY_SEVERITY, ActionPolicy, IntegrationKind


class ProxiedRequest(BaseModel):
    """The normalised form of an outbound sandbox request, transport-agnostic.

    The proxy builds one of these from whatever the sandbox emitted. A kind's
    ``match_request`` reads the URL, method and body.
    """

    method: str  # HTTP verb; compared case-insensitively
    path: str  # URL path; may include the query
    body: bytes | None = None  # raw body; a GraphQL app parses it
    url: str | None = None
    headers: dict[str, str] = Field(default_factory=dict)


class MatchedAction(BaseModel):
    """One action a request invoked, with the display strings the FE
    renders. Carried verbatim from matcher through DB JSONB to API."""

    model_config = ConfigDict(frozen=True)

    action_type: str
    display_name: str
    description: str
    policy: ActionPolicy
    # An ASK action whose stored policy is Auto: the Auto Approve Model
    # decides the request before it asks (sandbox_proxy/addons/gate.py).
    auto: bool = False


class GatedTarget(BaseModel):
    """The integration a gated request is attributed to. Lookups key off
    ``integration_id``, never ``app_name``, which is not unique."""

    model_config = ConfigDict(frozen=True)

    integration_id: int
    kind: IntegrationKind
    app_name: str


class AllMatchedActions(BaseModel):
    """Every action the request matched within the resolved integration.

    ``actions`` is sorted strictest-policy-first; ``governing_action`` returns the
    head, whose policy drives the gate's verdict. A batched GraphQL POST is
    the canonical multi-action case. ``target`` names the connected app/server
    the whole approval pipeline attributes the request to.
    """

    model_config = ConfigDict(frozen=True)

    actions: tuple[MatchedAction, ...]
    target: GatedTarget
    payload: dict[str, Any] = Field(default_factory=dict)

    @field_validator("actions")
    @classmethod
    def _strictest_first(
        cls, actions: tuple[MatchedAction, ...]
    ) -> tuple[MatchedAction, ...]:
        """Sort strictest-policy-first and reject empty, so ``actions[0]`` always
        drives the verdict however a producer built the tuple."""
        if not actions:
            raise ValueError("AllMatchedActions.actions must be non-empty")
        return tuple(
            sorted(actions, key=lambda a: POLICY_SEVERITY[a.policy], reverse=True)
        )

    @property
    def governing_action(self) -> MatchedAction:
        """The action whose policy drove the verdict (head of the sorted list)."""
        return self.actions[0]

    @property
    def app_name(self) -> str:
        return self.target.app_name


PersistedMatchedAction = Mapping[str, Any]
ActionLike = MatchedAction | PersistedMatchedAction


def actions_requiring_approval(actions: Iterable[ActionLike]) -> list[str]:
    """Return the action types whose policy requires a user approval.

    The live gate works with ``MatchedAction`` models while the approval API
    reads the same shape back from JSONB. Keeping both paths here avoids
    mismatched grant semantics between current and persisted requests.
    """
    action_types: set[str] = set()
    for action in actions:
        if isinstance(action, MatchedAction):
            policy = action.policy
            action_type = action.action_type
        else:
            try:
                policy = ActionPolicy(action["policy"])
            except (KeyError, TypeError, ValueError):
                continue
            raw_action_type = action.get("action_type")
            if not isinstance(raw_action_type, str):
                continue
            action_type = raw_action_type

        if policy is ActionPolicy.ASK:
            action_types.add(action_type)
    return sorted(action_types)
