from collections.abc import Sequence
from unittest.mock import patch

import pytest
from sqlalchemy.orm import Session

from onyx.agents.compaction import RECALL_TOOL_NAME, recall_index_header
from onyx.llm.model_request import ChatCompletionMessage
from onyx.llm.model_response import Delta
from onyx.llm.models import AssistantMessage, TextContent
from onyx.tools.tool_implementations.code_mode.sandbox import TOOLS_NAMESPACE
from tests.external_dependency_unit.answer.stream_test_utils import (
    create_chat_session,
    final_answer,
)
from tests.external_dependency_unit.code_mode_helpers import (
    ChatLLM,
    send,
    tool_step,
    tool_text,
)
from tests.external_dependency_unit.conftest import MakeTestUser

pytestmark = pytest.mark.usefixtures("full_deployment_setup", "mock_external_deps")

FACT = "The vault code is 4417."


def _text(prompt: Sequence[ChatCompletionMessage]) -> str:
    return "\n".join(message.model_dump_json() for message in prompt)


@pytest.mark.usefixtures("default_llm_provider")
def test_program_reads_a_tool_result_that_compaction_removed(
    db_session: Session, make_test_user: MakeTestUser
) -> None:
    user = make_test_user("compaction_recall")
    session = create_chat_session(db_session, user)
    # A named chat is not auto-named, so `invoke` makes only summaries.
    session.description = "Vault"
    db_session.commit()
    lookup = f"print({FACT!r} + ' filler' * 10000)"
    recall = "print(await tools.read_earlier_messages(query='vault code'))"
    llm = ChatLLM(
        [
            tool_step("execute_code", "lookup", {"code": lookup}),
            Delta(content="Noted."),
            tool_step("execute_code", "recall", {"code": recall}),
            lambda prompt: Delta(content=tool_text(prompt, "recall")),
        ]
    )
    summary = AssistantMessage(
        content=[TextContent(text="The user asked for a lookup earlier.")]
    )
    with patch.object(llm, "invoke", return_value=summary) as summarize:
        assert final_answer(send(session.id, user, llm, "Look up the code.")) == (
            "Noted."
        )
        assert summarize.call_count == 0
        llm.max_input_tokens = 8000
        answer = final_answer(send(session.id, user, llm, "What was the code?"))
    assert summarize.call_count > 0

    compacted_prompt = _text(llm.requests[2]["prompt"])
    assert (
        recall_index_header(f"{TOOLS_NAMESPACE}.{RECALL_TOOL_NAME}") in compacted_prompt
    )
    assert "4417" not in compacted_prompt
    assert "Removed messages that contain 'vault code', newest first:" in answer
    assert FACT in answer


@pytest.mark.usefixtures("default_llm_provider")
def test_direct_call_reads_a_removed_message_after_reload(
    db_session: Session, make_test_user: MakeTestUser
) -> None:
    user = make_test_user("compaction_recall_direct")
    session = create_chat_session(db_session, user)
    session.description = "Vault"
    db_session.commit()
    query: dict[str, object] = {"query": "vault code"}
    llm = ChatLLM(
        [
            Delta(content="Noted."),
            tool_step("read_earlier_messages", "recall", query),
            lambda prompt: Delta(content=tool_text(prompt, "recall")),
            tool_step("read_earlier_messages", "again", query),
            lambda prompt: Delta(content=tool_text(prompt, "again")),
        ]
    )
    summary = AssistantMessage(
        content=[TextContent(text="The user shared a long note earlier.")]
    )
    with patch.object(llm, "invoke", return_value=summary) as summarize:
        # The index preview shows the first 80 characters, so the fact comes later.
        note = "filler " * 20 + FACT + " filler" * 10000
        send(session.id, user, llm, note, code_mode=False)
        llm.max_input_tokens = 8000
        answer = final_answer(
            send(session.id, user, llm, "What was the code?", code_mode=False)
        )
        assert summarize.call_count > 0
        reloaded = final_answer(
            send(session.id, user, llm, "Again, the code?", code_mode=False)
        )

    assert "4417" not in _text(llm.requests[1]["prompt"])
    for prompt in (llm.requests[1]["prompt"], llm.requests[3]["prompt"]):
        assert recall_index_header(RECALL_TOOL_NAME) in _text(prompt)
        assert " filler" * 100 not in _text(prompt)
    assert FACT in answer
    assert FACT in reloaded
