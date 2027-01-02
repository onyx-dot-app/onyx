"""The request header values that tool argument overrides read.

A chat saves the values of the headers that its agent's overrides and the
preset hooks of its user's plugins read, so a turn that the server starts,
such as a turn after an approval, gets the values of the last request that
sent them. A queued message uses only the values of the request that queued
it, and they replace the saved ones. Other headers are never saved.
"""

from collections.abc import Collection, Mapping
from uuid import UUID

from sqlalchemy.orm import Session

from onyx.db.chat import get_named_agent_ids
from onyx.db.integration_policy import (
    list_chat_task_link_settings,
    list_persona_link_settings,
)
from onyx.db.models import ChatSession
from onyx.db.persona import get_delegated_personas_for_user
from onyx.integrations.models import ActionSettings
from onyx.skills.hook_runtime import active_plugin_hooks
from onyx.skills.models import PRESET_HOOK
from onyx.tools.argument_overrides import template_header_names


def _agent_header_names(
    db_session: Session, chat_session: ChatSession, named_agent_ids: Collection[int]
) -> set[str]:
    """The lowercase header names that the overrides of the chat's agent, of
    the agents that the chat's messages name with `@` and of the agents that Onyx
    can call read, and of its task's links in the chat of a scheduled run."""
    links: list[ActionSettings] = []
    # An earlier named agent's answer regenerates with the saved values.
    agent_ids = get_named_agent_ids(db_session, chat_session)
    if chat_session.persona_id is not None:
        agent_ids.add(chat_session.persona_id)
    agent_ids |= set(named_agent_ids)
    # Agents that Onyx can call run in child chats, outside this chat's agents.
    if chat_session.user is not None and chat_session.project_id is None:
        agent_ids |= {
            persona.id
            for persona in get_delegated_personas_for_user(
                db_session, chat_session.user
            )
        }
    for persona_id in agent_ids:
        links += list_persona_link_settings(db_session, persona_id).values()
    links += (list_chat_task_link_settings(db_session, chat_session.id) or {}).values()
    return {
        name
        for settings in links
        for arguments in settings.argument_overrides.values()
        for template in arguments.values()
        for name in template_header_names(template)
    }


def _preset_header_names(db_session: Session, user_id: UUID | None) -> set[str]:
    """The lowercase header names that the preset hooks of the plugins that
    are on for the user read."""
    if user_id is None:
        return set()
    return {
        name
        for hook in active_plugin_hooks(user_id, db_session)
        if hook.hook.type == PRESET_HOOK and hook.hook.arguments
        for template in hook.hook.arguments.values()
        for name in template_header_names(template)
    }


def override_header_values(
    db_session: Session,
    chat_session: ChatSession,
    request_headers: Mapping[str, str],
    named_agent_ids: Collection[int],
) -> dict[str, str]:
    """The request's values of the headers that the chat's overrides read,
    by lowercase name. Only the chat's owner queues messages, so the owner's
    presets apply."""
    given = {key.lower(): value for key, value in request_headers.items()}
    names = _agent_header_names(
        db_session, chat_session, named_agent_ids
    ) | _preset_header_names(db_session, chat_session.user_id)
    return {name: given[name] for name in names if name in given}


def turn_argument_headers__no_commit(
    db_session: Session,
    chat_session: ChatSession,
    request_headers: Mapping[str, str] | None,
    *,
    user_id: UUID | None,
    save: bool,
    named_agent_ids: Collection[int] = (),
    complete: bool = False,
) -> dict[str, str]:
    """The header values for the turn's argument overrides: the request's
    values, then the chat's saved values. With ``complete``, the request's
    values are the whole set, as for a queued message's own values. With
    ``save`` and request headers, the chat keeps the values of the headers
    that the overrides read. ``user_id`` is the user who sends the turn,
    whose plugins' presets apply. Any user can send to a chat without an
    owner, so there the presets read only the request's values."""
    agent_names = _agent_header_names(db_session, chat_session, named_agent_ids)
    names = agent_names | _preset_header_names(db_session, user_id)
    kept_names = names if chat_session.user_id is not None else agent_names
    saved = {
        name: value
        for name, value in (chat_session.tool_argument_headers or {}).items()
        if name in kept_names
    }
    if request_headers is None:
        return saved
    given = {key.lower(): value for key, value in request_headers.items()}
    values = {
        **({} if complete else saved),
        **{name: given[name] for name in names if name in given},
    }
    kept = {name: value for name, value in values.items() if name in kept_names}
    if save and kept != chat_session.tool_argument_headers:
        chat_session.tool_argument_headers = kept or None
    return values
