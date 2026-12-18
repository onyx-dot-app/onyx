import pytest

from onyx.chat.agent import ChatFeature
from onyx.file_store.models import ExtractedContextFiles
from onyx.llm.model_capabilities import ToolFamily
from onyx.tools.interface import Tool
from onyx.tools.tool_implementations.recall.recall_tool import ReadEarlierMessagesTool
from tests.unit.onyx.agents.fakes import ScriptedLLM


def _feature(tools: list[Tool], *, code_mode: bool) -> ChatFeature:
    return ChatFeature(
        messages=[],
        tools=tools,
        code_mode=code_mode,
        custom_agent_prompt=None,
        base_system_prompt="",
        context_files=ExtractedContextFiles(
            file_texts=[],
            image_files=[],
            use_as_search_filter=False,
            total_token_count=0,
            file_metadata=[],
            uncapped_token_count=None,
        ),
        persona=None,
        user_memory_context=None,
        llm=ScriptedLLM([], family=ToolFamily.CLAUDE),
    )


@pytest.mark.parametrize(
    ("tools", "code_mode", "recall_name"),
    [
        ([ReadEarlierMessagesTool()], True, "tools.read_earlier_messages"),
        ([ReadEarlierMessagesTool()], False, "read_earlier_messages"),
        ([], True, None),
    ],
    ids=["code-mode", "direct", "no-recall-tool"],
)
def test_compacted_history_names_the_recall_tool_as_the_model_calls_it(
    tools: list[Tool], code_mode: bool, recall_name: str | None
) -> None:
    assert _feature(tools, code_mode=code_mode).bind().recall_name == recall_name
