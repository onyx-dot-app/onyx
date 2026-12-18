"""Session-bound models take precedence over user and organization defaults."""

from onyx.db.models import ChatSession
from onyx.db.seeding.mock_ids import is_mock_chat_id
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.llm.interfaces import LLM
from onyx.server.query_and_chat.models import MessageOrigin, SendMessageRequest


def validate_session_request(request: SendMessageRequest) -> None:
    if not is_mock_chat_id(request.chat_session_id):
        return
    if not request.stream or request.origin != MessageOrigin.WEBAPP:
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            "Mock chats support the local chat interface only.",
        )
    if (
        request.file_descriptors
        or request.mentions
        or request.deep_research
        or request.llm_override is not None
        or request.llm_overrides
        or request.additional_context
        or request.chrome_context
        or request.browser
        or len(request.message) > 4096
        or (not request.message.strip() and (request.parent_message_id or 0) <= 0)
    ):
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT, "Demo chats support short text messages only."
        )


def session_model(chat: ChatSession, request: SendMessageRequest) -> LLM | None:
    if not is_mock_chat_id(chat.id):
        return None
    from onyx.db.seeding import chat_history_seeding
    from onyx.db.seeding.mock_llm import DemoLLM

    if (
        not chat_history_seeding.LOCAL_SEEDING
        or chat.incognito_record_mode is not None
        or request.chat_session_id != chat.id
    ):
        raise OnyxError(OnyxErrorCode.SESSION_NOT_FOUND, "Local demo chat unavailable.")
    validate_session_request(request)
    return DemoLLM()
