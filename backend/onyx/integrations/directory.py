"""The connector directory that a chat agent searches, and the apps that it
offers the user on a connect card.

The directory holds the integrations that the user can see, the
organization's own included; for an admin also those that are not available
to them. Each entry has the state that the member list shows
the user, and says whether this chat loads it and whether the agent may
offer it to the user unprompted. The agent's connector functions
(tools/tool_implementations/connectors/connector_tools.py) give it in each
model family's shape. Each call reads the directory again; building the
tools of a turn reads nothing.
"""

from collections.abc import Collection, Sequence

from sqlalchemy.orm import Session

from onyx.auth.permissions import has_global_permission
from onyx.db.enums import Permission
from onyx.db.integration import list_integration_actions_by_id
from onyx.db.models import User
from onyx.integrations.connection_models import ConnectionState
from onyx.integrations.models import (
    INTEGRATION_ENTRY_ID_PREFIX,
    OTHER_REQUEST_ACTION_KEY,
    ChatApps,
    DirectoryEntry,
    DirectoryState,
)
from onyx.integrations.service import list_member_integrations
from onyx.tools.tool_implementations.code_mode.tool_search import Bm25, tokens

# The stored action names that an entry shows, at most.
MAX_SAMPLE_TOOLS = 5


def directory_entries(
    user: User,
    db_session: Session,
    *,
    apps: ChatApps,
    suggested_unprompted: Collection[int],
) -> list[DirectoryEntry]:
    """Every entry the user can see, by name. ``apps``: the integrations
    that the chat can use (`chat_tools.py:chat_apps`); a connected one that
    the chat loads is enabled in the chat, and a card on request can connect
    one that the user turned off. ``suggested_unprompted``: the integrations that
    the agent offered unprompted earlier in the chat."""
    # An admin also sees the integrations that are not available to them, to
    # manage them.
    rows = list_member_integrations(
        user,
        db_session,
        each_integration=has_global_permission(user, Permission.MANAGE_ACTIONS),
    )
    listed = [row for row in rows if row.listed]
    actions = list_integration_actions_by_id([row.id for row in listed], db_session)
    entries = []
    for row in listed:
        # Connected in this chat: the chat loads it and its sign-in works,
        # whatever the user's Default Chat switch says (an agent's or a task's
        # links load it anyway).
        enabled = (
            row.id in apps.loaded and row.status.state is ConnectionState.CONNECTED
        )
        state = (
            DirectoryState.CONNECTED
            if enabled
            else DirectoryState(row.access.state.value)
        )
        available = row.id in apps.connectable
        entries.append(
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
                state=state,
                enabled_in_chat=enabled,
                available_in_chat=available,
                # The user can connect it alone, and the chat then loads it.
                may_suggest_unprompted=state is DirectoryState.NOT_CONNECTED
                and available
                and not enabled
                and row.id not in apps.turned_off
                and row.id not in suggested_unprompted,
                integration_id=row.id,
            )
        )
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
