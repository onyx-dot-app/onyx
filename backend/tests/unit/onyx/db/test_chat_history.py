from typing import cast
from unittest.mock import MagicMock

import pytest

from onyx.agents.execution_records import messages_for_model
from onyx.agents.models import ExecutionStatus, RunStatus
from onyx.chat.chat_utils import (
    _build_tool_call_response_history_message,
    capture_chat_history,
    convert_chat_history,
)
from onyx.chat.citation_utils import message_citation_sources
from onyx.chat.models import MessageRendering, PromptMetadata
from onyx.chat.prompt_formatting import prompt_metadata
from onyx.configs.constants import DocumentSource, MessageType
from onyx.db.models import (
    ChatMessage,
    ChatResponseItem,
    ChatSession,
    Persona,
    SearchDoc,
)
from onyx.file_store.models import ChatFileType, ChatLoadedFile
from onyx.llm.models import (
    AssistantMessage,
    TextContent,
    ToolCall,
    ToolResultMessage,
    UserMessage,
)
from onyx.prompts.chat_prompts import TOOL_CALL_RESPONSE_CROSS_MESSAGE


class TestBuildToolCallResponseHistoryMessage:
    def test_image_tool_uses_generated_images(self) -> None:
        message = _build_tool_call_response_history_message(
            tool_name="generate_image",
            generated_images=[{"file_id": "img-1", "revised_prompt": "p1"}],
            tool_call_response=None,
        )
        assert message == '[{"file_id": "img-1", "revised_prompt": "p1"}]'

    def test_non_image_tool_preserves_saved_result(self) -> None:
        message = _build_tool_call_response_history_message(
            tool_name="web_search",
            generated_images=None,
            tool_call_response='{"raw":"value"}',
        )
        assert message == '{"raw":"value"}'

    @pytest.mark.parametrize("saved_result", [None, ""])
    def test_missing_tool_result_uses_placeholder(
        self, saved_result: str | None
    ) -> None:
        assert (
            _build_tool_call_response_history_message(
                tool_name="web_search",
                generated_images=None,
                tool_call_response=saved_result,
            )
            == TOOL_CALL_RESPONSE_CROSS_MESSAGE
        )


class TestConvertChatHistory:
    """User attachments keep their original place in replayed history."""

    def _make_chat_message(
        self,
        message: str,
        message_type: MessageType,
        token_count: int = 5,
    ) -> MagicMock:
        msg = MagicMock()
        msg.id = 1
        msg.is_clarification = False
        msg.reasoning_tokens = None
        msg.response_status = None
        msg.search_docs = []
        msg.message = message
        msg.message_type = message_type
        msg.token_count = token_count
        msg.files = None
        msg.tool_calls = None
        return msg

    def test_user_images_stay_attached_to_original_user_message(
        self,
    ) -> None:
        user_image = ChatLoadedFile(
            file_id="user_image",
            content=b"",
            file_type=ChatFileType.IMAGE,
            filename="attachment.png",
            content_text=None,
            token_count=50,
        )

        chat_history = [
            self._make_chat_message("First question", MessageType.USER),
            self._make_chat_message("First answer", MessageType.ASSISTANT),
            self._make_chat_message("Second question", MessageType.USER),
        ]

        chat_history[0].files = [{"id": "user_image", "type": "image"}]

        result = convert_chat_history(
            chat_history=capture_chat_history(
                cast(list[ChatMessage], chat_history), {}, lambda s: len(s)
            ),
            files=[user_image],
            vm_paths={},
        )

        user_messages = [m for m in result.messages if m.role == "user"]
        assert len(user_messages) == 2

        first_user = user_messages[0]
        assert first_user.text == "First question"
        images = prompt_metadata(first_user).image_files
        assert images is not None
        assert [image.file_id for image in images] == ["user_image"]
        assert prompt_metadata(user_messages[-1]).image_files is None

    def test_tool_response_token_count_is_measured(self) -> None:
        """Saved results retain their content and use its measured token count."""
        tool_call = MagicMock()
        tool_call.turn_number = 0
        tool_call.tool_id = 1
        tool_call.tool_call_id = "call-1"
        tool_call.tool_call_arguments = {"queries": ["alpha"]}
        tool_call.tool_call_tokens = 12
        tool_call.generated_images = None
        tool_call.tool_call_response = "original tool output"

        assistant_msg = self._make_chat_message("final answer", MessageType.ASSISTANT)
        assistant_msg.tool_calls = [tool_call]

        chat_history = [
            self._make_chat_message("A question", MessageType.USER),
            assistant_msg,
        ]

        result = convert_chat_history(
            chat_history=capture_chat_history(
                cast(list[ChatMessage], chat_history),
                {1: "internal_search"},
                lambda s: len(s),
            ),
            files=[],
            vm_paths={},
        )

        tool_responses = [m for m in result.messages if m.role == "tool_result"]
        assert len(tool_responses) == 1
        assert tool_responses[0].text == "original tool output"
        assert prompt_metadata(tool_responses[0]).token_count == len(
            "original tool output"
        )

    def test_legacy_calls_replay_in_saved_order_with_and_without_tool_rows(
        self,
    ) -> None:
        def call(row_id: int, tab_index: int, tool_id: int | None) -> MagicMock:
            saved = MagicMock()
            saved.id = row_id
            saved.turn_number = 0
            saved.tab_index = tab_index
            saved.tool_id = tool_id
            saved.tool_call_id = f"call-{row_id}"
            saved.tool_call_arguments = {}
            saved.generated_images = None
            saved.tool_call_response = f"output {row_id}"
            return saved

        assistant_msg = self._make_chat_message("final answer", MessageType.ASSISTANT)
        # A code mode call has no tool row; order comes from the saved tabs.
        assistant_msg.tool_calls = [call(1, 1, None), call(2, 0, 7)]
        history = capture_chat_history(
            cast(list[ChatMessage], [assistant_msg]),
            {7: "internal_search"},
            lambda s: len(s),
        )
        results = [
            message
            for message in history[0].response_messages
            if isinstance(message, ToolResultMessage)
        ]
        assert [(m.tool_call_id, m.tool_name) for m in results] == [
            ("call-2", "internal_search"),
            ("call-1", "unknown"),
        ]


def test_replay_preserves_completed_tools_and_drops_partial_arguments() -> None:
    completed_call = AssistantMessage(
        content=[ToolCall(id="reused", name="lookup", arguments={})]
    )
    completed_result = ToolResultMessage(
        tool_call_id="reused", tool_name="lookup", content="Found"
    )
    partial = AssistantMessage(
        content=[
            TextContent(text="Checking another source"),
            ToolCall(id="reused", name="lookup", arguments={}),
        ],
        stop_reason="aborted",
    )

    replay = messages_for_model([completed_call, completed_result, partial])

    assert replay[:2] == [completed_call, completed_result]
    assert replay[-1].text == "Checking another source"
    assert isinstance(replay[-1], AssistantMessage)
    assert replay[-1].tool_calls == []
    assert len(partial.tool_calls) == 1
    assert replay[1] is completed_result


def test_saved_response_history_preserves_generation_content() -> None:
    response = ChatMessage(
        mentions=[],
        id=42,
        chat_session=ChatSession(),
        message_type=MessageType.ASSISTANT,
        message="Display answer",
        token_count=2,
        is_clarification=False,
        response_status=RunStatus.CANCELLED,
    )
    response.response_items = [
        ChatResponseItem(
            id="generation-1",
            chat_message_id=42,
            step_index=0,
            inputs=[],
            generation_status=ExecutionStatus.CANCELLED,
            message=AssistantMessage(
                id="generation-1", content=[TextContent(text="Accepted partial output")]
            ),
        ),
    ]

    history = capture_chat_history([response], {}, len)

    assert history[0].id == 42
    assert len(history[0].response_messages) == 1
    assistant = history[0].response_messages[0]
    assert isinstance(assistant, AssistantMessage)
    assert assistant.id == "generation-1"
    assert assistant.text == "Accepted partial output"


def test_another_agents_answer_gets_a_label_that_a_cut_keeps_with_it() -> None:
    response = ChatMessage(
        mentions=[],
        id=42,
        chat_session=ChatSession(persona=Persona(id=7, name="Budget Helper")),
        message_type=MessageType.ASSISTANT,
        message="Budget answer",
        token_count=2,
        is_clarification=False,
    )

    history = capture_chat_history([response], {}, len, turn_agent_id=0)

    label, answer = history[0].response_messages
    assert isinstance(label, UserMessage)
    assert "Budget Helper" in label.text
    assert isinstance(label.metadata, PromptMetadata)
    assert label.metadata.is_input_context
    assert label.metadata.labels_next
    assert isinstance(answer, AssistantMessage)


def test_saved_file_citations_restore_without_search_tool_results() -> None:
    response = ChatMessage(
        mentions=[],
        id=42,
        chat_session=ChatSession(),
        message_type=MessageType.ASSISTANT,
        message="Evidence [7]",
        token_count=2,
        is_clarification=False,
        response_status=RunStatus.COMPLETE,
    )
    response.search_docs = [
        SearchDoc(
            id=12,
            document_id="previous-project-file",
            chunk_ind=0,
            semantic_id="Project.txt",
            link="https://example.com/project",
            blurb="Evidence",
            source_type=DocumentSource.FILE,
            boost=0,
            hidden=False,
            doc_metadata={},
            score=1,
            is_internet=False,
            match_highlights=[],
        )
    ]
    response.response_items = [
        ChatResponseItem(
            id="generation-1",
            chat_message_id=42,
            step_index=0,
            inputs=[],
            generation_status=ExecutionStatus.COMPLETE,
            message=AssistantMessage.model_validate_json(
                AssistantMessage(
                    id="generation-1", content=[TextContent(text="Evidence [7]")]
                ).model_dump_json()
            ),
            rendering=MessageRendering(
                citation_documents={7: "previous-project-file"}
            ).model_dump(mode="json"),
        )
    ]

    history = capture_chat_history([response], {}, len)
    assistant = history[0].response_messages[0]
    assert assistant.text == "Evidence [7]"
    assert {
        number: source.document_id
        for number, source in message_citation_sources(assistant).items()
    } == {7: "previous-project-file"}
    assert response.response_items[0].message.metadata is None
