import json

import httpx2

from tests.integration.common_utils.managers.chat import ChatSessionManager


def test_chat_can_answer_after_a_failed_code_mode_call() -> None:
    placement = {"turn_index": 0, "tab_index": 0}
    packets = [
        {"reserved_assistant_message_id": 12, "mentions": []},
        {
            "placement": placement,
            "obj": {"type": "code_mode_delta", "status": "failed", "error": "Bad code"},
        },
        {"placement": placement, "obj": {"type": "message_delta", "content": "Done"}},
    ]
    response = httpx2.Response(200, text="\n".join(map(json.dumps, packets)))
    chat = ChatSessionManager.analyze_response(response)
    assert chat.full_message == "Done"
    assert chat.error is None
