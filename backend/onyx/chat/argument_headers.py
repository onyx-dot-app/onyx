"""The request header values that tool argument overrides read.

A chat saves the values of the headers that its agent's overrides read, so a
turn that the server starts, such as a turn after an approval, gets the
values of the last request that sent them. Other headers are never saved.
"""

from collections.abc import Mapping

from sqlalchemy.orm import Session

from onyx.db.models import ChatSession
from onyx.integrations.models import ActionSettings
from onyx.integrations.policy import persona_link_settings
from onyx.tools.argument_overrides import template_header_names


def override_header_names(links: Mapping[int, ActionSettings]) -> set[str]:
    """The lowercase header names that the argument overrides read."""
    return {
        name
        for settings in links.values()
        for arguments in settings.argument_overrides.values()
        for template in arguments.values()
        for name in template_header_names(template)
    }


def turn_argument_headers__no_commit(
    db_session: Session,
    chat_session: ChatSession,
    request_headers: Mapping[str, str] | None,
    *,
    save: bool,
) -> dict[str, str]:
    """The header values for the turn's argument overrides: the request's
    values, then the chat's saved values. With ``save`` and request headers,
    the chat keeps the values of the headers that the overrides read."""
    if chat_session.persona_id is None:
        return {}
    names = override_header_names(
        persona_link_settings(db_session, chat_session.persona_id)
    )
    saved = chat_session.tool_argument_headers or {}
    given = {key.lower(): value for key, value in (request_headers or {}).items()}
    values = {
        name: given[name] if name in given else saved[name]
        for name in names
        if name in given or name in saved
    }
    if save and request_headers is not None and values != saved:
        chat_session.tool_argument_headers = values or None
    return values
