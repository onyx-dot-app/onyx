"""The apps that a chat offers on connect cards, and the integrations that
the user connects from them (state: db/chat_connections.py).

A Connect answer saves the card's answer only while a card of this chat can
connect the integration (`chat_apps`) and its sign-in works. Each agent of the
chat then loads the integration at its next step: an agent whose tools lack
it adds its tools as deferred code mode functions, and the agent tells its
model "<App> is connected." once (`ChatFeature._connection_notices`). When
no response runs, the chat's next turn starts by itself and does the same.
"""

from collections.abc import Callable, Collection, Sequence
from typing import NamedTuple
from uuid import UUID

from pydantic import JsonValue
from sqlalchemy.orm import Session

from onyx.db.chat import get_chat_session_by_id, get_named_agent_ids, lock_agent
from onyx.db.chat_connections import (
    Connection,
    card_agent_path,
    connections_since_previous_turn,
)
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import QuestionAnsweredVia, QuestionOutcome
from onyx.db.models import ChatSession, User
from onyx.db.persona import (
    get_delegated_personas_for_user,
    get_persona_names,
    user_can_access_persona,
)
from onyx.db.question_request import resolve_question_requests__no_commit
from onyx.db.scheduled_task import resume_needs_integration_run__no_commit
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.integrations.access import turn_on_after_connect__no_commit
from onyx.integrations.chat_tools import (
    build_integration_chat_tools,
    chat_apps,
)
from onyx.integrations.service import check_chat_can_use
from onyx.tools.interface import Tool
from onyx.tools.models import IntegrationChatRequest
from onyx.tools.tool_implementations.question.models import ConnectTarget


class CardAgent(NamedTuple):
    """The agent of a connect card that the chat can use again."""

    name: str
    # The user named it with `@` in the chat: its chat goes on with
    # `send_message` to this path. Else (None) Onyx calls it again.
    path: str | None = None


def card_agent(
    db_session: Session, user: User, chat_session: ChatSession, agent_id: int
) -> CardAgent | None:
    """The agent of a card that Onyx called or that the user named with `@`
    in the chat, while the user can still use it; else None."""
    if agent_id in get_named_agent_ids(db_session, chat_session):
        # Viewing is enough: a shared or public agent is not the user's own.
        if user_can_access_persona(db_session, agent_id, user):
            name = get_persona_names(db_session, [agent_id]).get(agent_id)
            return CardAgent(name=name, path="") if name else None
        return None
    personas = get_delegated_personas_for_user(db_session, user, agent_id)
    return CardAgent(name=personas[0].name) if personas else None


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
    card is not open. Connect is refused (OnyxError) unless the card's agent
    (the chat's, or the agent that Onyx called) uses the integration, the
    user can still use that agent, and its sign-in works; then the chat uses
    it from now on, and a scheduled run that failed for it runs on."""
    if connected:
        # Commits the session when it loads an MCP server's actions, so it
        # runs before the answer is saved.
        check_chat_can_use(target.integration_id, target.name, user, db_session)
        if (
            target.agent_id is not None
            and card_agent(db_session, user, chat_session, target.agent_id) is None
        ) or target.integration_id not in chat_apps(
            db_session, user, chat_session, target.agent_id
        ).connectable:
            raise OnyxError(
                OnyxErrorCode.INVALID_INPUT,
                f"This chat does not use {target.name}",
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
    if connected:
        turn_on_after_connect__no_commit(
            user,
            target.integration_id,
            chat_session.persona_id if target.agent_id is None else target.agent_id,
            chat_session.id,
            db_session,
        )
        resume_needs_integration_run__no_commit(db_session, chat_session.id, user)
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
        *,
        agent_id: int | None = None,
    ) -> None:
        """`response_id`: the turn's root response; the agents read the
        Connect answers since the chat's previous response started.
        `agent_id`: the agent of `request` is an agent that Onyx called, so
        its own links pick the integrations, not the chat's."""
        self._chat_session_id = chat_session_id
        self._response_id = response_id
        self._user = user
        self._request = request
        self._agent_id = agent_id

    def recent(self) -> list[Connection]:
        """The Connect answers that an agent of the turn can still have to
        tell its model of."""
        with get_session_with_current_tenant() as db_session:
            return connections_since_previous_turn(
                db_session, self._chat_session_id, self._response_id
            )

    def called_agents(self, connections: Sequence[Connection]) -> dict[UUID, CardAgent]:
        """For the chat's agent: the agent that showed the card of each of
        those answers, by request ID, when Onyx called it or the user named
        it with `@`, the user can still use it, and its links still load the
        integration (`card_agent`). The chat's agent can then call it again,
        or go on with its chat; it does not load the integration itself.
        Empty for an agent that Onyx called."""
        if self._agent_id is not None:
            return {}
        called = [c for c in connections if c.agent_id is not None]
        agents: dict[UUID, CardAgent] = {}
        if not called:
            return agents
        with get_session_with_current_tenant() as db_session:
            chat_session = get_chat_session_by_id(
                self._chat_session_id, self._user.id, db_session
            )
            for agent_id in dict.fromkeys(c.agent_id for c in called):
                if agent_id is None:
                    continue
                agent = card_agent(db_session, self._user, chat_session, agent_id)
                if agent is None:
                    continue
                loaded = chat_apps(
                    db_session, self._user, chat_session, agent_id
                ).loaded
                for connection in called:
                    if (
                        connection.agent_id == agent_id
                        and connection.integration_id in loaded
                    ):
                        # A named agent goes on in the chat that showed the
                        # card.
                        agents[connection.request_id] = (
                            agent
                            if agent.path is None
                            else agent._replace(
                                path=card_agent_path(db_session, connection.request_id)
                                or ""
                            )
                        )
        return agents

    def tools(self, integration_ids: Collection[int]) -> list[Tool]:
        """The tools of those integrations that this chat uses; none for one
        whose sign-in does not work now."""
        with get_session_with_current_tenant() as db_session:
            chat_session = get_chat_session_by_id(
                self._chat_session_id, self._user.id, db_session
            )
            used = (
                set(integration_ids)
                & chat_apps(db_session, self._user, chat_session, self._agent_id).loaded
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
