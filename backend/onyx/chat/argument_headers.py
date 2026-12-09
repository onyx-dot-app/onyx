"""The request header values that tool argument overrides read.

A chat saves the values of the headers that its overrides read, so a turn
that the server starts, such as a turn after an approval, gets the values of
the last request that sent them. A queued message keeps the values of the
request that queued it. Other headers are never saved.
"""

from collections.abc import Mapping

from sqlalchemy.orm import Session

from onyx.db.integration_policy import list_chat_task_links
from onyx.db.models import ChatSession
from onyx.integrations.models import ActionSettings
from onyx.integrations.policy import parse_action_settings, persona_link_settings
from onyx.skills.hook_runtime import active_plugin_hooks
from onyx.skills.models import PRESET_HOOK
from onyx.tools.argument_overrides import template_header_names


def _override_header_names(db_session: Session, chat_session: ChatSession) -> set[str]:
    """The lowercase header names that the overrides of the chat's agent
    read, of its task's links in the chat of a scheduled run, and of the
    preset hooks of the plugins that are on for the chat's user."""
    links: list[ActionSettings] = []
    if chat_session.persona_id is not None:
        links += persona_link_settings(db_session, chat_session.persona_id).values()
    links += [
        parse_action_settings(link.action_settings)
        for link in list_chat_task_links(db_session, chat_session.id) or []
    ]
    templates = [
        template
        for settings in links
        for arguments in settings.argument_overrides.values()
        for template in arguments.values()
    ]
    if chat_session.user_id is not None:
        templates += [
            template
            for hook in active_plugin_hooks(chat_session.user_id, db_session)
            if hook.hook.type == PRESET_HOOK and hook.hook.arguments
            for template in hook.hook.arguments.values()
        ]
    return {name for template in templates for name in template_header_names(template)}


def override_header_values(
    db_session: Session, chat_session: ChatSession, request_headers: Mapping[str, str]
) -> dict[str, str]:
    """The request's values of the headers that the chat's overrides read,
    by lowercase name."""
    given = {key.lower(): value for key, value in request_headers.items()}
    return {
        name: given[name]
        for name in _override_header_names(db_session, chat_session)
        if name in given
    }


def turn_argument_headers__no_commit(
    db_session: Session,
    chat_session: ChatSession,
    request_headers: Mapping[str, str] | None,
    *,
    save: bool,
    complete: bool = False,
) -> dict[str, str]:
    """The header values for the turn's argument overrides: the request's
    values, then the chat's saved values. With ``complete``, the request's
    values are the whole set, as for a queued message's own values. With
    ``save`` and request headers, the chat keeps the values of the headers
    that the overrides read."""
    names = _override_header_names(db_session, chat_session)
    saved = {
        name: value
        for name, value in (chat_session.tool_argument_headers or {}).items()
        if name in names
    }
    if request_headers is None:
        return saved
    given = {key.lower(): value for key, value in request_headers.items()}
    values = {
        **({} if complete else saved),
        **{name: given[name] for name in names if name in given},
    }
    if save and values != chat_session.tool_argument_headers:
        chat_session.tool_argument_headers = values or None
    return values
