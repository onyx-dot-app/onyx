"""Prompt assembly preserves history and makes retained file references usable."""

from functools import partial

import pytest

from onyx.agents.compaction import working_messages
from onyx.agents.models import CompactionCheckpoint
from onyx.chat.context_snapshot import StepContext
from onyx.chat.models import ContextSnapshot, PromptMetadata
from onyx.chat.prompt_formatting import prompt_metadata
from onyx.chat.prompt_utils import prepare_prompt
from onyx.context.search.models import SearchDocsResponse
from onyx.file_store.models import (
    ChatFileType,
    ChatLoadedFile,
    ContextFileMetadata,
    ExtractedContextFiles,
    FileToolMetadata,
)
from onyx.llm.interfaces import LLMConfig
from onyx.llm.models import (
    AssistantMessage,
    Message,
    SystemMessage,
    TextContent,
    ThinkingBlock,
    ThinkingContent,
    ToolCall,
    ToolResultMessage,
    UserMessage,
)


def test_stable_preamble_precedes_history_and_dynamic_reminders() -> None:
    history: list[Message] = [
        UserMessage(content="Earlier question"),
        AssistantMessage(content=[TextContent(text="Earlier answer")]),
        UserMessage(content="Current question"),
        AssistantMessage(content=[ToolCall(id="search", name="search", arguments={})]),
        ToolResultMessage(
            tool_call_id="search", tool_name="search", content="Evidence"
        ),
    ]
    original = [message.model_dump() for message in history]
    context = ExtractedContextFiles(
        file_texts=["Project evidence"],
        image_files=[],
        use_as_search_filter=False,
        total_token_count=16,
        uncapped_token_count=16,
        file_metadata=[
            ContextFileMetadata(
                file_id="project",
                filename="project.txt",
                file_content="Project evidence",
            )
        ],
        file_metadata_for_tool=[
            FileToolMetadata(
                file_id="large", filename="large.txt", approx_char_count=100000
            )
        ],
    )
    result = prepare_prompt(
        system_prompt=SystemMessage(content="System instructions"),
        custom_agent_prompt=SystemMessage(content="Task instructions"),
        messages=history,
        reminder_message=UserMessage(
            content="Cite sources", metadata=PromptMetadata(is_reminder=True)
        ),
        context_files=context,
        token_counter=len,
        available_tool_names={"read_file"},
        search_passage_cache={},
    )
    assert [message.text for message in result[:2]] == [
        "System instructions",
        "Task instructions",
    ]
    assert '"title": "project.txt"' in result[2].text
    assert '"contents": "Project evidence"' in result[2].text
    assert [message.text for message in result[3:8]] == [
        "Earlier question",
        "Earlier answer",
        "Current question",
        "",
        "Evidence",
    ]
    assert 'file_id="large"' in result[8].text
    assert result[9].text == "Cite sources"
    assert len(result) == 10
    assert isinstance(result[6], AssistantMessage)
    assert result[6].tool_calls[0].id == "search"
    assert [message.model_dump() for message in history] == original
    assert prompt_metadata(result[0]).should_cache


def test_session_files_follow_the_instructions_and_precede_context_files() -> None:
    context = ExtractedContextFiles(
        file_texts=["Project evidence"],
        image_files=[],
        use_as_search_filter=False,
        total_token_count=16,
        uncapped_token_count=16,
        file_metadata=[
            ContextFileMetadata(
                file_id="project",
                filename="project.txt",
                file_content="Project evidence",
            )
        ],
    )
    snapshot = ContextSnapshot(files="Files in this chat")
    result = prepare_prompt(
        system_prompt=SystemMessage(content="System instructions"),
        custom_agent_prompt=SystemMessage(content="Task instructions"),
        agent_instructions="Agent role",
        subagent_type_instructions="Subagent job",
        context=StepContext(
            change=None,
            snapshot=snapshot,
            base=snapshot,
            base_message_id=None,
            told={},
            shape=None,
        ),
        messages=[UserMessage(content="Question")],
        reminder_message=None,
        context_files=context,
        token_counter=len,
        search_passage_cache={},
    )
    # Instructions go from general to specific: a later one takes priority.
    assert [message.text for message in result[:5]] == [
        "System instructions",
        "Agent role",
        "Task instructions",
        "Subagent job",
        "Files in this chat",
    ]
    assert '"title": "project.txt"' in result[5].text
    assert result[6].text == "Question"
    assert all(prompt_metadata(message).should_cache for message in result[:6])


def test_project_image_is_in_preamble_without_changing_user_history() -> None:
    image = ChatLoadedFile(
        file_id="image",
        filename="image.png",
        content=b"image",
        file_type=ChatFileType.IMAGE,
        content_text=None,
        token_count=100,
    )
    history: list[Message] = [
        UserMessage(
            content="Describe the image",
        )
    ]
    result = prepare_prompt(
        system_prompt=None,
        custom_agent_prompt=None,
        messages=history,
        reminder_message=None,
        context_files=ExtractedContextFiles(
            file_texts=[],
            image_files=[image],
            use_as_search_filter=False,
            total_token_count=100,
            uncapped_token_count=100,
            file_metadata=[],
        ),
        token_counter=len,
        available_tool_names={"read_file"},
        search_passage_cache={},
    )
    images = [
        image
        for message in result
        for image in (prompt_metadata(message).image_files or [])
    ]
    assert [image.file_id for image in images] == ["image"]
    assert prompt_metadata(result[0]).image_files == [image]
    assert prompt_metadata(result[0]).image_token_count == 100
    assert result[1].text == "Describe the image"
    assert prompt_metadata(history[0]).image_files is None


@pytest.mark.parametrize("keep_first_file", [True, False])
def test_file_reader_metadata_covers_only_missing_file_contents(
    keep_first_file: bool,
) -> None:
    first = FileToolMetadata(
        file_id="first", filename="first.txt", approx_char_count=100
    )
    second = FileToolMetadata(
        file_id="second", filename="second.txt", approx_char_count=200
    )
    history: list[Message] = []
    if keep_first_file:
        history.append(
            UserMessage(
                content="First file contents", metadata=PromptMetadata(file_id="first")
            )
        )
    history.append(UserMessage(content="Compare the files"))
    result = prepare_prompt(
        system_prompt=None,
        custom_agent_prompt=None,
        messages=history,
        reminder_message=None,
        context_files=None,
        token_counter=len,
        available_tool_names={"read_file"},
        all_injected_file_metadata={"first": first, "second": second},
        search_passage_cache={},
    )
    metadata = result[-1].text
    assert "read_file" in metadata
    assert 'file_id="second"' in metadata
    assert ('file_id="first"' in metadata) is not keep_first_file
    assert [message.text for message in result[:-1]] == [
        message.text for message in history
    ]


@pytest.mark.parametrize(
    "history", [[], [AssistantMessage(content=[TextContent(text="Summary")])]]
)
def test_prompt_can_be_rebuilt_without_a_user_message(history: list[Message]) -> None:
    result = prepare_prompt(
        system_prompt=SystemMessage(content="System"),
        custom_agent_prompt=SystemMessage(content="Task"),
        messages=history,
        reminder_message=None,
        context_files=None,
        token_counter=len,
        available_tool_names={"read_file"},
        search_passage_cache={},
    )
    assert [message.text for message in result] == [
        "System",
        "Task",
        *[message.text for message in history],
    ]


@pytest.mark.parametrize("with_model", [False, True])
def test_prompt_preserves_historical_and_current_evidence_after_checkpoint(
    with_model: bool,
) -> None:
    prior_result = ToolResultMessage(
        tool_call_id="old",
        tool_name="web_search",
        content="Old evidence",
        metadata=PromptMetadata(token_count=9000),
    )
    image_result = ToolResultMessage(
        tool_call_id="image",
        tool_name="generate_image",
        content='[{"file_id":"image"}]',
    )
    current_result = ToolResultMessage(
        tool_call_id="new",
        tool_name="web_search",
        content="Current evidence",
    )
    history: list[Message] = [
        UserMessage(content="First question"),
        AssistantMessage(id="first-answer", content=[TextContent(text="First answer")]),
        prior_result,
        image_result,
        UserMessage(content="Next question"),
        current_result,
    ]
    checkpoint = CompactionCheckpoint(
        summary="First exchange",
        covered_through_message_id="first-answer",
    )
    original = [message.model_dump() for message in history]
    request = prepare_prompt(
        working_messages(history, checkpoint),
        system_prompt=None,
        custom_agent_prompt=None,
        reminder_message=None,
        context_files=None,
        token_counter=len,
        available_tool_names={"read_file"},
        llm_config=LLMConfig(
            model_provider="openai",
            model_name="test",
            temperature=0,
            max_input_tokens=4096,
        )
        if with_model
        else None,
        search_passage_cache={},
    )
    results = [message for message in request if isinstance(message, ToolResultMessage)]
    assert [message.text for message in results] == [
        "Old evidence",
        image_result.text,
        "Current evidence",
    ]
    if with_model:
        assert results[0].metadata is None
        assert results[0].estimated_tokens == 9000
    else:
        assert prompt_metadata(results[0]).token_count == 9000
    assert prior_result.text == "Old evidence"
    assert prompt_metadata(prior_result).token_count == 9000
    assert [message.model_dump() for message in history] == original


@pytest.mark.parametrize("with_model", [False, True])
def test_prompt_output_shares_history_without_changing_it(
    with_model: bool,
) -> None:
    history: list[Message] = [
        UserMessage(content="Question", metadata=PromptMetadata()),
        AssistantMessage(
            content=[
                ThinkingContent(
                    text="Thinking",
                    blocks=[ThinkingBlock(thinking="Thinking", signature="signed")],
                ),
                ToolCall(
                    id="search", name="search", arguments={"queries": ["original"]}
                ),
            ]
        ),
        ToolResultMessage(
            tool_call_id="search",
            tool_name="search",
            content="Evidence",
            details=SearchDocsResponse(
                search_docs=[], citation_mapping={1: "document"}
            ),
        ),
    ]
    system = SystemMessage(content="System", metadata=PromptMetadata())
    user_info = SystemMessage(content="User info", metadata=PromptMetadata())
    custom = SystemMessage(content="Custom instructions", metadata=PromptMetadata())
    reminder = UserMessage(
        content="Cite sources", metadata=PromptMetadata(is_reminder=True)
    )
    inputs = [*history, system, user_info, custom, reminder]
    originals = [message.model_copy(deep=True) for message in inputs]
    assemble = partial(
        prepare_prompt,
        search_passage_cache={},
        system_prompt=system,
        user_info_prompt=user_info,
        custom_agent_prompt=custom,
        reminder_message=reminder,
        context_files=None,
        token_counter=len,
        llm_config=LLMConfig(
            model_provider="openai",
            model_name="test",
            temperature=0,
            max_input_tokens=4096,
        )
        if with_model
        else None,
    )
    result = assemble(tuple(history))
    expected = [message.model_copy(deep=True) for message in result]
    assert inputs == originals
    assistant = next(
        message for message in result if isinstance(message, AssistantMessage)
    )
    assert assistant.thinking_blocks == [
        ThinkingBlock(thinking="Thinking", signature="signed")
    ]
    # Output messages are new objects that share nested content with the
    # history; replacing their fields does not change the history.
    recorded_assistant, recorded_result = history[1], history[2]
    assert isinstance(recorded_assistant, AssistantMessage)
    assert isinstance(recorded_result, ToolResultMessage)
    assert assistant.tool_calls[0] is recorded_assistant.tool_calls[0]
    tool_result = next(
        message for message in result if isinstance(message, ToolResultMessage)
    )
    if with_model:
        assert tool_result.details is None
    else:
        assert tool_result.details is recorded_result.details
    tool_result.content = "Changed evidence"
    for message in result:
        if isinstance(message, (UserMessage, SystemMessage)):
            message.content = "changed"
        message.metadata = None
    assert inputs == originals
    assert assemble(tuple(history)) == expected


@pytest.mark.parametrize(
    "tools, expected",
    [
        ({"read_file", "internal_search"}, "read_file"),
        ({"internal_search"}, "internal search"),
        ({"exec_command"}, "read them with shell commands"),
        ({"bash"}, "read them with shell commands"),
        ({"web_search"}, "no tool here can read them"),
        (set(), "no tool here can read them"),
    ],
)
def test_omitted_file_notice_uses_only_available_readers(
    tools: set[str], expected: str
) -> None:
    metadata = FileToolMetadata(
        file_id="file-id",
        filename="report.pdf",
        approx_char_count=2000,
    )
    messages = prepare_prompt(
        [UserMessage(content="Summarize the report")],
        system_prompt=None,
        custom_agent_prompt=None,
        reminder_message=None,
        context_files=None,
        token_counter=len,
        all_injected_file_metadata={metadata.file_id: metadata},
        available_tool_names=tools,
        search_passage_cache={},
    )
    notice = next(message.text for message in messages if "report.pdf" in message.text)
    assert expected in notice
    if "read_file" not in tools:
        assert "read_file" not in notice
        assert ("attachments/" in notice) == bool(tools & {"exec_command", "bash"})
        assert metadata.file_id not in notice
        assert "Do not guess" in notice
        assert "search the web" in notice


def test_omitted_file_notice_lists_unindexed_files_as_unreadable() -> None:
    indexed = FileToolMetadata(
        file_id="pdf-id", filename="report.pdf", approx_char_count=2000
    )
    code = FileToolMetadata(
        file_id="py-id",
        filename="analyze.py",
        approx_char_count=2000,
        indexed=False,
    )
    messages = prepare_prompt(
        [UserMessage(content="Check the script against the report")],
        system_prompt=None,
        custom_agent_prompt=None,
        reminder_message=None,
        context_files=None,
        token_counter=len,
        all_injected_file_metadata={
            indexed.file_id: indexed,
            code.file_id: code,
        },
        available_tool_names={"internal_search"},
        search_passage_cache={},
    )
    notice = next(m.text for m in messages if "analyze.py" in m.text)
    search_part, unreadable_part = notice.split("no tool here can read them")
    assert "report.pdf" in search_part and "analyze.py" not in search_part
    assert "analyze.py" in unreadable_part
