"""The request header values that tool argument overrides read.

A chat saves the values of the headers that its agent's overrides and the
preset hooks of its user's plugins read, so a turn that the server starts,
such as a turn after an approval, gets the values of the last request that
sent them. A queued message uses only the values of the request that queued
it, and they replace the saved ones. Other headers are never saved.
"""

from collections.abc import Mapping
from uuid import UUID

from sqlalchemy.orm import Session

from onyx.db.integration_policy import list_chat_task_links
from onyx.db.models import ChatSession
from onyx.integrations.models import ActionSettings
from onyx.integrations.policy import parse_action_settings, persona_link_settings
from onyx.skills.hook_runtime import active_plugin_hooks
from onyx.skills.models import PRESET_HOOK
from onyx.tools.argument_overrides import template_header_names


def _agent_header_names(db_session: Session, chat_session: ChatSession) -> set[str]:
    """The lowercase header names that the overrides of the chat's agent
    read, and of its task's links in the chat of a scheduled run."""
    links: list[ActionSettings] = []
    if chat_session.persona_id is not None:
        links += persona_link_settings(db_session, chat_session.persona_id).values()
    links += [
        parse_action_settings(link.action_settings)
        for link in list_chat_task_links(db_session, chat_session.id) or []
    ]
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


def _override_header_names(
    db_session: Session, chat_session: ChatSession, user_id: UUID | None
) -> set[str]:
    """The lowercase header names that the chat's agent and the preset hooks
    of the user who sends the turn read."""
    return _agent_header_names(db_session, chat_session) | _preset_header_names(
        db_session, user_id
    )


def override_header_values(
    db_session: Session, chat_session: ChatSession, request_headers: Mapping[str, str]
) -> dict[str, str]:
    """The request's values of the headers that the chat's overrides read,
    by lowercase name. Only the chat's owner queues messages, so the owner's
    presets apply."""
    given = {key.lower(): value for key, value in request_headers.items()}
    return {
        name: given[name]
        for name in _override_header_names(
            db_session, chat_session, chat_session.user_id
        )
        if name in given
    }


def turn_argument_headers__no_commit(
    db_session: Session,
    chat_session: ChatSession,
    request_headers: Mapping[str, str] | None,
    *,
    user_id: UUID | None,
    save: bool,
    complete: bool = False,
) -> dict[str, str]:
    """The header values for the turn's argument overrides: the request's
    values, then the chat's saved values. With ``complete``, the request's
    values are the whole set, as for a queued message's own values. With
    ``save`` and request headers, the chat keeps the values of the headers
    that the overrides read. ``user_id`` is the user who sends the turn,
    whose plugins' presets apply. Any user can send to a chat without an
    owner, so there the presets read only the request's values."""
    agent_names = _agent_header_names(db_session, chat_session)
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
