"""Integration rows for integration tests, written to the stack's database.

An MCP server made through the admin MCP routes has no integration, and chat
offers no action of it. These helpers make the integration of such a server,
its actions, agent links and policy rows. They name actions by key and store
the action ids."""

from collections.abc import Mapping, Sequence
from uuid import UUID

from sqlalchemy import delete, select

from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import IntegrationActionPolicyValue, LinkValue
from onyx.db.integration_policy import (
    list_persona_link_settings,
    write_persona_integration_links__no_commit,
)
from onyx.db.models import (
    Integration,
    IntegrationAction,
    IntegrationActionPolicy,
)
from onyx.integrations.models import ActionSettings, PersonaIntegrationLink


def action_ids(integration_id: int) -> dict[str, int]:
    """The id of each stored action of the integration, by key."""
    with get_session_with_current_tenant() as db_session:
        return {
            key: action_id
            for key, action_id in db_session.execute(
                select(IntegrationAction.key, IntegrationAction.id).where(
                    IntegrationAction.integration_id == integration_id
                )
            ).tuples()
        }


def link_persona(
    persona_id: int, integration_id: int, action_settings: ActionSettings
) -> None:
    """Set the agent's link to the integration, as the agent editor saves it.
    The other links of the agent stay."""
    with get_session_with_current_tenant() as db_session:
        links = list_persona_link_settings(db_session, persona_id)
        links[integration_id] = action_settings
        write_persona_integration_links__no_commit(
            persona_id,
            [
                PersonaIntegrationLink(integration_id=link_id, action_settings=settings)
                for link_id, settings in links.items()
            ],
            db_session,
        )
        db_session.commit()


def only_actions(integration_id: int, actions: Sequence[str]) -> ActionSettings:
    """The settings the migration writes for an agent with these MCP tools:
    each other action is blocked."""
    ids = action_ids(integration_id)
    return ActionSettings(
        default=LinkValue.BLOCKED,
        actions={ids[action]: LinkValue.INHERIT for action in actions},
    )


def set_admin_policies(
    integration_id: int,
    policies: Mapping[str, IntegrationActionPolicyValue] | None = None,
    *,
    users_can_save_always_allow: bool | None = None,
) -> None:
    """Replace the admin rows of these actions (by key), as the admin Actions
    tab saves them."""
    ids = action_ids(integration_id)
    with get_session_with_current_tenant() as db_session:
        for action, policy in (policies or {}).items():
            db_session.execute(
                delete(IntegrationActionPolicy).where(
                    IntegrationActionPolicy.integration_id == integration_id,
                    IntegrationActionPolicy.action_id == ids[action],
                    IntegrationActionPolicy.user_id.is_(None),
                )
            )
            db_session.add(
                IntegrationActionPolicy(
                    integration_id=integration_id,
                    action_id=ids[action],
                    policy=policy,
                )
            )
        if users_can_save_always_allow is not None:
            db_session.get_one(
                Integration, integration_id
            ).users_can_save_always_allow = users_can_save_always_allow
        db_session.commit()


def save_always_allow(integration_id: int, user_id: UUID, action: str) -> None:
    """The user's saved Always allow for the action with this key."""
    action_id = action_ids(integration_id)[action]
    with get_session_with_current_tenant() as db_session:
        db_session.add(
            IntegrationActionPolicy(
                integration_id=integration_id,
                action_id=action_id,
                user_id=user_id,
                policy=IntegrationActionPolicyValue.ALLOW,
            )
        )
        db_session.commit()
