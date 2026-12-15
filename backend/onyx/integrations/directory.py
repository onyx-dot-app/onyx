"""The connector directory that a chat agent searches, and the apps that it
offers the user on a connect card.

The directory holds the integrations that the user can see, the
organization's own included, and for an admin also the catalog entries
that nobody has set up. Each entry has the state that the member list shows
the user, and says whether this chat loads it and whether the agent may
offer it to the user unprompted. The agent's connector functions
(tools/tool_implementations/connectors/connector_tools.py) give it in each
model family's shape. Each call reads the directory again; building the
tools of a turn reads nothing.
"""

from collections.abc import Collection, Sequence
from uuid import UUID

from sqlalchemy.orm import Session

from onyx.auth.permissions import has_global_permission
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import Permission
from onyx.db.integration import (
    get_integration_by_id,
    list_integration_actions_by_id,
)
from onyx.db.models import User
from onyx.db.tools import list_saved_call_arguments
from onyx.integrations.call_credentials import (
    resolve_call_credentials,
    scope_step_up,
)
from onyx.integrations.integration_catalog import CATALOG
from onyx.integrations.models import (
    CATALOG_ENTRY_ID_PREFIX,
    INTEGRATION_ENTRY_ID_PREFIX,
    OTHER_REQUEST_ACTION_KEY,
    CallCredentials,
    DirectoryEntry,
    DirectoryState,
)
from onyx.integrations.service import list_member_integrations
from onyx.tools.tool_implementations.code_mode.tool_search import Bm25, tokens

# The stored action names that an entry shows, at most.
MAX_SAMPLE_TOOLS = 5
# What the arguments of an offer call name its intent and its entries by, in
# the family whose offer takes an intent.
PROACTIVE_INTENT = "proactive"


def directory_entries(
    user: User,
    db_session: Session,
    *,
    loaded_integration_ids: Collection[int],
    suggested_unprompted: Collection[str],
) -> list[DirectoryEntry]:
    """Every entry the user can see, by name. ``loaded_integration_ids``: the
    integrations that this chat's agent link and tool options load.
    ``suggested_unprompted``: the entries that the agent offered unprompted
    earlier in the chat."""
    admin = has_global_permission(user, Permission.MANAGE_ACTIONS)
    # An admin's rows cover each integration, so the catalog entries that
    # nobody set up are the others.
    rows = list_member_integrations(user, db_session, each_integration=admin)
    listed = [row for row in rows if row.listed]
    actions = list_integration_actions_by_id([row.id for row in listed], db_session)
    set_up = {row.catalog_key for row in rows if row.catalog_key is not None}
    entries = [
        DirectoryEntry(
            id=f"{INTEGRATION_ENTRY_ID_PREFIX}{row.id}",
            name=row.name,
            description=row.description or "",
            # No chat tool sends the other-request action.
            sample_tools=[
                action.key
                for action in actions[row.id]
                if action.available and action.key != OTHER_REQUEST_ACTION_KEY
            ][:MAX_SAMPLE_TOOLS],
            state=DirectoryState(row.access.state.value),
            enabled_in_chat=row.id in loaded_integration_ids,
            may_suggest_unprompted=False,
            integration_id=row.id,
        )
        for row in listed
    ]
    if admin:
        entries += [
            DirectoryEntry(
                id=f"{CATALOG_ENTRY_ID_PREFIX}{entry.key}",
                name=entry.name,
                description=entry.description,
                sample_tools=[],
                state=DirectoryState.NOT_SET_UP,
                enabled_in_chat=False,
                may_suggest_unprompted=False,
                catalog_key=entry.key,
            )
            for entry in CATALOG.values()
            if entry.key not in set_up
        ]
    # The user can act alone: connect it, or as an admin set it up.
    entries = [
        entry.model_copy(
            update={
                "may_suggest_unprompted": entry.state
                in (DirectoryState.NOT_CONNECTED, DirectoryState.NOT_SET_UP)
                and not entry.enabled_in_chat
                and entry.id not in suggested_unprompted
            }
        )
        for entry in entries
    ]
    return sorted(entries, key=lambda entry: (entry.name.lower(), entry.id))


def rank_entries(
    entries: Sequence[DirectoryEntry], query: str, limit: int
) -> list[DirectoryEntry]:
    """The entries that match any term of ``query``: those that match more
    terms first, then by BM25 score over name, description and sample tool
    names. A query with no terms gives the entries in their order."""
    query_terms = set(tokens(query))
    if not query_terms:
        return list(entries[:limit])
    index = Bm25(
        [
            # The name counts twice, so a match on it ranks above a match in
            # prose; lowercase, "GitHub" also matches "github" as one word.
            f"{entry.name} {entry.name.lower()} {entry.description} "
            f"{' '.join(entry.sample_tools)}"
            for entry in entries
        ]
    )
    ranked = sorted(
        (
            (matched, score, position)
            for position, (matched, score) in enumerate(
                zip(
                    index.matched_terms(query_terms),
                    index.scores(query_terms),
                    strict=True,
                )
            )
            if matched
        ),
        key=lambda item: (-item[0], -item[1], item[2]),
    )
    return [entries[position] for _, _, position in ranked[:limit]]


def suggested_unprompted_ids(
    db_session: Session,
    chat_session_id: UUID,
    offer_tool_name: str,
    entry_ids_argument: str,
) -> set[str]:
    """The entries that the chat's saved calls of ``offer_tool_name`` offered
    unprompted. A refused offer showed nothing."""
    return {
        entry_id
        for arguments in list_saved_call_arguments(
            db_session, chat_session_id, offer_tool_name
        )
        if arguments.get("intent") == PROACTIVE_INTENT
        and isinstance(ids := arguments.get(entry_ids_argument), list)
        for entry_id in ids
        if isinstance(entry_id, str)
    }


def request_scope_step_up(user: User, integration_id: int) -> None:
    """Set the user's connection to Needs reconnect when its next sign-in
    asks for scopes that it was not granted, as a call that a server refused
    for a missing scope does (`scope_step_up`), so the connect card offers
    Reconnect."""
    with get_session_with_current_tenant() as db_session:
        integration = get_integration_by_id(integration_id, db_session)
        credentials = (
            resolve_call_credentials(integration, user, db_session)
            if integration is not None
            else None
        )
    if isinstance(credentials, CallCredentials):
        scope_step_up(credentials, rejected_token_fingerprint=None)
