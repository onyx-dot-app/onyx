from typing import Any, overload

from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.integration import (
    get_integration_action,
    list_integration_actions_by_id,
)
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.integrations.kinds.api import write_unwritten_api_actions
from onyx.tools.models import ActionPreference, IntegrationEntry, ToolOptions


@overload
def resolve_action_names(options: ToolOptions) -> ToolOptions: ...


@overload
def resolve_action_names(options: None) -> None: ...


def resolve_action_names(options: ToolOptions | None) -> ToolOptions | None:
    """The tool options with the deprecated name form (``allowed[].actions``,
    and ``preferred`` with ``integration_id`` and ``action``) turned into
    action ids, and a preference by id given its integration. A name must
    name exactly one action of its integration, and an id must be an action
    of its integration."""
    if options is None:
        return None
    entries = [
        entry
        for entry in options.allowed or []
        if isinstance(entry, IntegrationEntry)
        and (entry.actions is not None or entry.action_ids)
    ]
    preferred = (
        options.preferred if isinstance(options.preferred, ActionPreference) else None
    )
    update: dict[str, Any] = {}
    if (
        preferred is not None
        and preferred.action_id is not None
        and preferred.integration_id is None
    ):
        # A stored preference names its integration, so a client can drop the
        # preference of an integration that is off.
        with get_session_with_current_tenant() as db_session:
            action = get_integration_action(preferred.action_id, db_session)
        if action is None:
            raise OnyxError(
                OnyxErrorCode.INVALID_INPUT, f"Unknown action {preferred.action_id}"
            )
        preferred = preferred.model_copy(
            update={"integration_id": action.integration_id}
        )
        update["preferred"] = preferred
    integration_ids = {entry.integration_id for entry in entries}
    if preferred is not None and preferred.integration_id is not None:
        integration_ids.add(preferred.integration_id)
    if not integration_ids:
        return options.model_copy(update=update) if update else options
    # A name of an API integration whose actions were never written resolves
    # too.
    write_unwritten_api_actions(integration_ids)
    with get_session_with_current_tenant() as db_session:
        actions = list_integration_actions_by_id(integration_ids, db_session)
    by_name: dict[tuple[int, str], list[int]] = {}
    for integration_id, stored in actions.items():
        for action in stored:
            by_name.setdefault((integration_id, action.key), []).append(action.id)

    def action_id_of(integration_id: int, name: str) -> int:
        matches = by_name.get((integration_id, name), [])
        if len(matches) != 1:
            raise OnyxError(
                OnyxErrorCode.INVALID_INPUT,
                f"The action name {name!r} of integration {integration_id} "
                + (
                    "matches no action"
                    if not matches
                    else "matches more than one action"
                )
                + ". Send the action id in action_ids or action_id.",
            )
        return matches[0]

    def checked(integration_id: int, action_ids: list[int]) -> list[int]:
        known = {action.id for action in actions.get(integration_id, [])}
        unknown = sorted(set(action_ids) - known)
        if unknown:
            raise OnyxError(
                OnyxErrorCode.INVALID_INPUT,
                f"Unknown actions of integration {integration_id}: "
                + ", ".join(str(action_id) for action_id in unknown),
            )
        return action_ids

    if entries:
        update["allowed"] = [
            entry.model_copy(
                update={
                    "action_ids": checked(
                        entry.integration_id,
                        [
                            *(entry.action_ids or []),
                            *(
                                action_id_of(entry.integration_id, name)
                                for name in entry.actions or []
                            ),
                        ],
                    ),
                    "actions": None,
                }
            )
            if isinstance(entry, IntegrationEntry) and entry in entries
            else entry
            for entry in options.allowed or []
        ]
    if preferred is not None:
        if preferred.action_id is None:
            update["preferred"] = ActionPreference(
                integration_id=preferred.integration_id,
                action_id=action_id_of(
                    preferred.integration_id or 0, preferred.action or ""
                ),
            )
        elif preferred.integration_id is not None:
            checked(preferred.integration_id, [preferred.action_id])
    return options.model_copy(update=update) if update else options
