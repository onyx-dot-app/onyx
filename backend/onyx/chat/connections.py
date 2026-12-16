"""The apps that a chat offers on connect cards, and the integrations that
the user connects from them (state: db/chat_connections.py).

A Connect answer saves the card's answer only while a card of this chat can
connect the integration (`chat_apps`) and its sign-in works. Each agent of the
chat then loads the integration at its next step: an agent whose tools lack
it adds its tools as deferred code mode functions, and the agent tells its
model "<App> is connected." once (`ChatFeature._connection_notices`). When
no response runs, the chat's next turn starts by itself and does the same.
"""

from collections.abc import Callable, Collection
from uuid import UUID

from pydantic import JsonValue
from sqlalchemy.orm import Session

from onyx.db.chat import get_chat_session_by_id, lock_agent
from onyx.db.chat_connections import Connection, connections_since_previous_turn
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import QuestionAnsweredVia, QuestionOutcome
from onyx.db.integration import get_integration_by_id
from onyx.db.models import ChatSession, User
from onyx.db.question_request import resolve_question_requests__no_commit
from onyx.db.scheduled_task import resume_needs_integration_run__no_commit
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.integrations.access import turn_on_after_connect__no_commit
from onyx.integrations.chat_tools import (
    build_integration_chat_tools,
    chat_apps,
)
from onyx.integrations.service import check_chat_can_use, signed_in
from onyx.tools.interface import Tool
from onyx.tools.models import IntegrationChatRequest
from onyx.tools.tool_implementations.question.models import ConnectTarget


def answer_connect_card__no_commit(
    db_session: Session,
    user: User,
    chat_session: ChatSession,
    request_id: UUID,
    target: ConnectTarget,
    *,
    connected: bool,
    answers: list[dict[str, JsonValue]],
) -> bool:
    """Save the answer to the chat's open card of `target`; False when the
    card is not open. Connect is refused (OnyxError) unless this chat uses
    the integration and its sign-in works; then the chat uses it from now
    on, and a scheduled run that failed for it runs on."""
    if connected:
        integration = (
            get_integration_by_id(target.integration_id, db_session)
            if target.integration_id is not None
            else None
        )
        if integration is None:
            raise OnyxError(OnyxErrorCode.INVALID_INPUT, f"Set up {target.name} first")
        # Commits the session when it loads an MCP server's actions, so it
        # runs before the answer is saved.
        check_chat_can_use(integration.id, integration.name, user, db_session)
        if integration.id not in chat_apps(db_session, user, chat_session).connectable:
            raise OnyxError(
                OnyxErrorCode.INVALID_INPUT,
                f"This chat does not use {integration.name}",
            )
    lock_agent(db_session, str(chat_session.id))
    if not resolve_question_requests__no_commit(
        db_session,
        QuestionOutcome.ANSWERED,
        question_request_ids=[request_id],
        answered_via=QuestionAnsweredVia.CARD,
        answers=answers,
    ):
        return False
    if connected and target.integration_id is not None:
        turn_on_after_connect__no_commit(
            user,
            target.integration_id,
            chat_session.persona_id,
            chat_session.id,
            db_session,
        )
        resume_needs_integration_run__no_commit(
            db_session,
            chat_session.id,
            lambda integration_id: (
                (recorded := get_integration_by_id(integration_id, db_session))
                is not None
                and signed_in(recorded, user, db_session)
            ),
        )
    return True


class ChatConnections:
    """The integrations that the user connected from the chat's connect
    cards, as the agents of one turn read and load them."""

    def __init__(
        self,
        chat_session_id: UUID,
        response_id: int,
        user: User,
        request: Callable[[Session], IntegrationChatRequest],
    ) -> None:
        """`response_id`: the turn's root response; the agents read the
        Connect answers since the chat's previous response started."""
        self._chat_session_id = chat_session_id
        self._response_id = response_id
        self._user = user
        self._request = request

    def recent(self) -> list[Connection]:
        """The Connect answers that an agent of the turn can still have to
        tell its model of."""
        with get_session_with_current_tenant() as db_session:
            return connections_since_previous_turn(
                db_session, self._chat_session_id, self._response_id
            )

    def tools(self, integration_ids: Collection[int]) -> list[Tool]:
        """The tools of those integrations that this chat uses; none for one
        whose sign-in does not work now."""
        with get_session_with_current_tenant() as db_session:
            chat_session = get_chat_session_by_id(
                self._chat_session_id, self._user.id, db_session
            )
            used = (
                set(integration_ids)
                & chat_apps(db_session, self._user, chat_session).loaded
            )
            if not used:
                return []
            return [
                tool
                for tool in build_integration_chat_tools(
                    db_session, self._user, self._request(db_session)
                )
                if tool.integration_action is not None
                and tool.integration_action.integration_id in used
            ]
