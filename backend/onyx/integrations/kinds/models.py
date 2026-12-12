from collections.abc import Callable
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from onyx.file_store.models import SessionFile
from onyx.integrations.models import CallCredentials, IntegrationConfig
from onyx.tools.models import ToolApprovalScope


def _no_approval(_action_id: int) -> ToolApprovalScope | None:
    return None


class ChatToolContext(BaseModel):
    """What chat gives a kind to build the tools of one integration for one
    turn. The caller resolves the credentials and the policies."""

    model_config = ConfigDict(frozen=True)

    user_id: UUID | None = None
    user_email: str | None = None
    chat_session_id: UUID | None = None
    message_id: int | None = None
    # The files of the chat that its agent can use.
    session_files: list[SessionFile] = []
    credentials: CallCredentials
    config: IntegrationConfig | None = None
    additional_headers: dict[str, str] = {}
    mcp_headers: dict[str, str] | None = None
    # The approval scope of a call of the action with this id.
    approval_for: Callable[[int], ToolApprovalScope | None] = _no_approval
