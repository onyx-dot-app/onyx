from typing import Any, overload

from onyx.db.chat import check_tool_options_size
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.integration import (
    get_action_integration_ids,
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
    name exactly one action of its integration, and an id must not be an
    action of another integration. An id that is no longer an action (a
    refresh deleted it) drops out, as does a preference of such an action."""
    if options is None:
        return None
    check_tool_options_size(options)
    entries = [
        entry
        for entry in options.allowed or []
        if isinstance(entry, IntegrationEntry)
        and (entry.actions is not None or entry.action_ids)
    ]
    preferred = (
        options.preferred if isinstance(options.preferred, ActionPreference) else None
    )
    if not entries and preferred is None:
        return options
    named_integration_ids = {
        entry.integration_id for entry in entries if entry.actions is not None
    }
    if preferred is not None and preferred.action_id is None:
        named_integration_ids.add(preferred.integration_id or 0)
    # A name of an API integration whose actions were never written resolves
    # too.
    if named_integration_ids:
        write_unwritten_api_actions(named_integration_ids)
    with get_session_with_current_tenant() as db_session:
        integration_of = get_action_integration_ids(
            {
                *(
                    action_id
                    for entry in entries
                    for action_id in entry.action_ids or []
                ),
                *(
                    [preferred.action_id]
                    if preferred is not None and preferred.action_id is not None
                    else []
                ),
            },
            db_session,
        )
        actions = list_integration_actions_by_id(named_integration_ids, db_session)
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

    def stored_ids(integration_id: int, action_ids: list[int]) -> list[int]:
        """The ids that are still actions of the integration. Saved options
        can name an action that a refresh deleted since; an action of another
        integration is refused."""
        foreign = sorted(
            action_id
            for action_id in action_ids
            if integration_of.get(action_id, integration_id) != integration_id
        )
        if foreign:
            raise OnyxError(
                OnyxErrorCode.INVALID_INPUT,
                f"The actions {', '.join(map(str, foreign))} are not actions of "
                f"integration {integration_id}.",
            )
        return [action_id for action_id in action_ids if action_id in integration_of]

    update: dict[str, Any] = {}
    if entries:
        update["allowed"] = [
            entry.model_copy(
                update={
                    "action_ids": [
                        *stored_ids(entry.integration_id, entry.action_ids or []),
                        *(
                            action_id_of(entry.integration_id, name)
                            for name in entry.actions or []
                        ),
                    ],
                    "actions": None,
                }
            )
            if isinstance(entry, IntegrationEntry)
            and (entry.actions is not None or entry.action_ids)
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
        elif preferred.integration_id is None:
            # A stored preference names its integration, so a client can drop
            # the preference of an integration that is off.
            integration_id = integration_of.get(preferred.action_id)
            update["preferred"] = (
                preferred.model_copy(update={"integration_id": integration_id})
                if integration_id is not None
                else None
            )
        elif not stored_ids(preferred.integration_id, [preferred.action_id]):
            update["preferred"] = None
    return options.model_copy(update=update) if update else options
