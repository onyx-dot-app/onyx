"""Exercise goal admission and completion without polling the chat for work."""

from collections.abc import Callable
from uuid import uuid4

import pytest

from onyx.chat.goal_models import GoalView
from onyx.llm.model_capabilities import ToolFamily
from onyx.llm.override_models import LLMOverride
from onyx.tools.tool_implementations.code_mode.shapes import CODE_MODE_SHAPES
from tests.integration.common_utils.constants import API_SERVER_URL
from tests.integration.common_utils.http_client import client
from tests.integration.common_utils.managers.chat import ChatSessionManager
from tests.integration.common_utils.managers.mock_llm import (
    MockLLMScript,
    tool_call_reply,
)
from tests.integration.common_utils.test_models import DATestLLMProvider, DATestUser
from tests.integration.mock_services.mock_llm_server.models import (
    Reply,
    RequestConditions,
    ToolCall,
)


@pytest.mark.parametrize("family", [ToolFamily.OPENAI, ToolFamily.CLAUDE])
def test_goal_continues_after_the_first_stream_ends(
    admin_user: DATestUser,
    mock_llm: MockLLMScript,
    mock_llm_of_family: Callable[[ToolFamily], DATestLLMProvider | None],
    family: ToolFamily,
) -> None:
    provider = mock_llm_of_family(family)
    nonce = uuid4().hex
    objective = f"Verify that the two invoice totals agree ({nonce})."
    item = {"step": "Check invoice totals", "status": "in_progress"}
    evidence = "Both invoices total $84."
    mock_llm.conversation(
        nonce,
        tool_call_reply(
            ToolCall(id="goal", name="create_goal", arguments={"objective": objective}),
            ToolCall(id="list", name="update_plan", arguments={"plan": [item]}),
            shape=CODE_MODE_SHAPES[family],
        ),
        Reply(
            text="I recorded the comparison.",
            conditions=RequestConditions(has_results_for=["goal"]),
        ),
        tool_call_reply(
            ToolCall(
                id="finish",
                name="update_goal",
                arguments={
                    "status": "complete",
                    "reason": "The reported totals match.",
                    "evidence": [evidence],
                },
            ),
            shape=CODE_MODE_SHAPES[family],
            conditions=RequestConditions(prompt_contains=["Check invoice totals"]),
        ),
        Reply(text=evidence, conditions=RequestConditions(has_results_for=["finish"])),
        conditions=RequestConditions(prompt_contains=[nonce], has_tools=True),
    )
    chat = ChatSessionManager.create(user_performing_action=admin_user)
    first = ChatSessionManager.send_message(
        chat_session_id=chat.id,
        message=f"Start a goal and keep working until you verify both invoices. {objective} Each invoice totals $84.",
        accepts_follow_ups=True,
        llm_override=LLMOverride(
            model_configuration_id=provider.model_configuration_ids[0],
        )
        if provider
        else None,
        user_performing_action=admin_user,
    )
    assert first.error is None
    assert any(
        packet["obj"].get("response_type") == "checklist"
        and packet["obj"]["data"]["plan"] == [item]
        for packet in first.packets
    )
    mock_llm.wait_for_requests(
        nonce,
        4,
        timeout=60,
        failure_message="Goal never completed without a chat status poll",
    )
    response = client.get(
        f"{API_SERVER_URL}/chat/chat-session/{chat.id}/status",
        headers=admin_user.headers,
    )
    response.raise_for_status()
    goal = GoalView.model_validate(response.json()["goal"])
    assert goal.status == "complete"
    assert goal.tokens_used > 0
    assert goal.checklist is not None
    assert goal.checklist.model_dump()["plan"] == [item]
    assert goal.objective == objective
    assert goal.evidence == [evidence]
    assert goal.tip_message_id != goal.origin_message_id
    history = client.get(
        f"{API_SERVER_URL}/chat/get-chat-session/{chat.id}",
        headers=admin_user.headers,
    )
    history.raise_for_status()
    assert any(
        packet["obj"].get("response_type") == "checklist"
        and packet["obj"]["data"]["plan"] == [item]
        for message in history.json()["packets"]
        for packet in message
    )
