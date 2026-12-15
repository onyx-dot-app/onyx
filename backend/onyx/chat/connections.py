"""The integrations that the user connects from a connect card while a chat's
root agent runs. The connect route writes a connection input
(db/chat_inputs.py:enqueue_connection__no_commit); the root's next step reads
it, and its feature adds the integration's tools as deferred code mode
functions (ChatFeature._take_connections)."""

from collections.abc import Callable
from uuid import UUID

from sqlalchemy.orm import Session

from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.models import User
from onyx.integrations.chat_tools import build_integration_chat_tools
from onyx.tools.interface import Tool
from onyx.tools.models import IntegrationChatRequest


class ChatConnections:
    """Loads a connected integration's tools as the turn's tools hold them."""

    def __init__(
        self,
        chat_session_id: UUID,
        user: User,
        request: Callable[[Session], IntegrationChatRequest],
    ) -> None:
        self._chat_session_id = chat_session_id
        self._user = user
        self._request = request

    def tools(self, integration_id: int) -> list[Tool]:
        """The integration's tools for this turn; none when its sign-in does
        not work now or the chat does not use it."""
        with get_session_with_current_tenant() as db_session:
            return [
                tool
                for tool in build_integration_chat_tools(
                    db_session, self._user, self._request(db_session)
                )
                if tool.integration_action is not None
                and tool.integration_action.integration_id == integration_id
            ]
