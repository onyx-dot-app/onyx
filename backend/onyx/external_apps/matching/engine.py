"""Recognize app actions independently of saved permission settings."""

import re
from collections.abc import Iterable, Mapping
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from onyx.db.enums import (
    POLICY_SEVERITY,
    ActionPolicy,
    ExternalAppType,
    IntegrationKind,
)
from onyx.external_apps.matching.request import MatchContext, ProxiedRequest
from onyx.external_apps.matching.rules import rule_matches
from onyx.external_apps.models import OTHER_REQUEST_ACTION_KEY
from onyx.external_apps.providers.actions import EndpointSpec, GraphQLOp
from onyx.external_apps.providers.registry import get_endpoint_catalog
from onyx.integrations.models import ApiShape
from onyx.utils.logger import setup_logger

logger = setup_logger()


class MatchedAction(BaseModel):
    """One catalog action a request invoked, with the display strings the
    FE renders. Carried verbatim from matcher through DB JSONB to API."""

    model_config = ConfigDict(frozen=True)

    action_type: str
    display_name: str
    description: str
    policy: ActionPolicy
    # The stored integration action; None for a request that names no stored
    # action, such as an MCP tool that no listing has returned yet.
    action_id: int | None = None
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
    # The shape of an API integration; None for an MCP server. The chat tool
    # hint of the gate reads it (``addons/gate.py:_chat_tool_hint``).
    api_shape: ApiShape | None = None
    # The MCP server that the request goes to: a hook names an MCP tool by
    # its server, also a tool with no stored action. None for an API.
    mcp_server_id: int | None = None


class AllMatchedActions(BaseModel):
    """Every catalog action the request matched within the resolved app.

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


def asked_actions(actions: Iterable[ActionLike]) -> list[MatchedAction]:
    """The actions whose policy requires a user approval.

    The live gate works with ``MatchedAction`` models while the approval API
    reads the same shape back from JSONB. Keeping both paths here avoids
    mismatched grant semantics between current and persisted requests.
    """
    asked: list[MatchedAction] = []
    for action in actions:
        if not isinstance(action, MatchedAction):
            try:
                action = MatchedAction.model_validate(action)
            except ValidationError:
                continue
        if action.policy is ActionPolicy.ASK:
            asked.append(action)
    return asked


def action_identity(action: MatchedAction) -> str:
    """The action that a grant or a recheck names: the stored action id, or
    the name of an action with no stored row."""
    return (
        f"id:{action.action_id}"
        if action.action_id is not None
        else f"key:{action.action_type}"
    )


def actions_requiring_approval(actions: Iterable[ActionLike]) -> list[str]:
    """The identity (``action_identity``) of each action whose policy
    requires a user approval."""
    return sorted({action_identity(action) for action in asked_actions(actions)})


def url_matches_patterns(url: str, regexes: Iterable[str]) -> bool:
    """True when ``url`` fully matches one of ``regexes``. A malformed
    built-in regex is skipped."""
    for regex in regexes:
        try:
            if re.fullmatch(regex, url):
                return True
        except re.error:
            logger.warning("skipping malformed upstream_url_pattern %r", regex)
    return False


def _has_unknown_graphql_field(
    matched_endpoints: Iterable[EndpointSpec], context: MatchContext
) -> bool:
    """Whether a GraphQL request also invokes a root field that no matched
    action covers. A document or batch can mix a known read with an unknown
    mutation, and the unknown field must not take the read's policy. A
    document that names no root field (no ``query``, a persisted query, a
    syntax error) could run any operation."""
    known = {
        (rule.operation_type, rule.field)
        for endpoint in matched_endpoints
        for rule in endpoint.matches
        if isinstance(rule, GraphQLOp)
    }
    if not known:
        return False
    if not all(context.graphql_documents):
        return True
    return any(invocation not in known for invocation in context.graphql_invocations)


def recognize_actions(
    app_type: ExternalAppType,
    request: ProxiedRequest,
) -> tuple[MatchedAction, ...]:
    """Identify actions with catalog defaults, strictest first. The proxy
    resolves saved policies."""
    context = MatchContext(request)
    catalog = get_endpoint_catalog(app_type)
    matched_endpoints = [
        endpoint
        for endpoint in catalog
        if any(rule_matches(rule, context) for rule in endpoint.matches)
    ]
    matched = [
        MatchedAction(
            action_type=endpoint.id,
            display_name=endpoint.normalised_name,
            description=endpoint.description,
            policy=endpoint.default_policy,
        )
        for endpoint in matched_endpoints
    ]
    if not matched or _has_unknown_graphql_field(matched_endpoints, context):
        matched.append(
            MatchedAction(
                action_type=OTHER_REQUEST_ACTION_KEY,
                display_name="Any other request",
                description=f"{request.method} {request.path}",
                policy=ActionPolicy.ASK,
            )
        )
    return tuple(sorted(matched, key=lambda a: POLICY_SEVERITY[a.policy], reverse=True))
