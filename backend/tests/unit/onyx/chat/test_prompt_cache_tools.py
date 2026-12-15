"""Tool definitions open the cached prompt (backend/AGENTS.md, "Tool exposure
and the prompt cache"): what can change during a chat changes only the
deferred functions, never the direct tool definitions or the run tool's
description."""

from collections.abc import Iterator
from contextlib import contextmanager
from typing import NamedTuple
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest

from onyx.chat import execution
from onyx.chat.agent import ChatFeature
from onyx.configs.chat_configs import SESSION_FILE_LIST_MAX_FILES
from onyx.db.models import User
from onyx.file_store.models import ExtractedContextFiles, SessionFile, SessionFileSource
from onyx.integrations.models import ApprovalMode
from onyx.llm.cancellation import CancellationSignal
from onyx.llm.model_capabilities import ToolFamily
from onyx.skills.models import ChatSkill
from onyx.tools.interface import Tool
from onyx.tools.models import SearchToolUsage
from onyx.tools.tool_implementations.question.question_tool import QuestionTool
from onyx.tools.tool_implementations.sandbox.models import BrowserTarget
from tests.unit.onyx.agents.fakes import ScriptedLLM
from tests.unit.onyx.tools.code_mode.fakes import FakeMCPTool, echo

# Inputs that the user changes on purpose, so a change of the definitions is
# accepted: the chat's tool toggles (web search, open_url, internal search
# options) and whether the sandbox is available. The test holds the toggles
# and checks each sandbox setting on its own.
ACCEPTED_EXCEPTIONS = ("tool toggles", "sandbox availability")


class Chat(NamedTuple):
    """What can change during a chat."""

    integrations: dict[str, list[str]]
    # The chat has tool files, so it gets read_file.
    tool_files: bool
    # The chat has more files than its prompt lists, so it gets list_files.
    many_files: bool
    chrome_connected: bool
    skills: list[ChatSkill]


STATES = [
    Chat({}, False, False, False, []),
    Chat({"acme": ["list-tickets"]}, False, False, True, []),
    Chat(
        {"acme": ["list-tickets", "get-ticket"], "beta": ["search"]},
        True,
        True,
        False,
        [
            ChatSkill(
                name="notes", folder="notes", description="Notes.", version_id=uuid4()
            )
        ],
    ),
    Chat({"beta": ["search"]}, True, False, True, []),
]


@contextmanager
def _no_database(mcp_tools: list[Tool]) -> Iterator[None]:
    """The turn's tools without a database: the integrations' tools are
    `mcp_tools`."""
    with (
        patch("onyx.tools.tool_constructor.get_session_with_current_tenant_if_none"),
        patch("onyx.tools.tool_constructor.get_current_search_settings"),
        patch("onyx.tools.tool_constructor.get_default_document_index"),
        patch("onyx.tools.tool_constructor.integration_chat_request"),
        patch("onyx.tools.tool_constructor.get_builtin_tool"),
        patch(
            "onyx.tools.tool_constructor.build_integration_chat_tools",
            return_value=mcp_tools,
        ),
        patch.object(execution, "_plugin_hook_attacher", return_value=None),
        patch(
            "onyx.tools.tool_implementations.skills.skill_tools.get_session_with_current_tenant"
        ),
        patch(
            "onyx.tools.tool_implementations.skills.skill_tools.unavailable_need_names",
            return_value=[],
        ),
    ):
        yield


def _definitions(
    chat: Chat, family: ToolFamily, sandbox: bool, user: User, chat_session_id: str
) -> dict[str, str]:
    llm = ScriptedLLM([], family=family)
    setup = MagicMock()
    setup.responses[0].llm = llm
    setup.responses[0].message_id = 1
    setup.tool_configuration.tools = []
    setup.tool_configuration.persona_id = 0
    setup.enable_memory_tool = False
    setup.new_msg_req.internal_search_filters = None
    setup.new_msg_req.tool_options = None
    setup.new_msg_req.timezone = "UTC"
    setup.search_params.project_id_filter = None
    setup.search_params.persona_id_filter = None
    setup.search_params.search_usage = SearchToolUsage.AUTO
    setup.slack_context = None
    setup.persona_id = 0
    setup.chat_session_id = chat_session_id
    setup.user_message_id = 1
    setup.custom_tool_additional_headers = {}
    setup.mcp_headers = {}
    setup.argument_headers = {}
    setup.available_files.user_file_ids = []
    setup.available_files.chat_file_ids = []
    setup.available_files.chat_has_tool_files = chat.tool_files
    setup.session_files = [
        SessionFile(
            file_id=str(index), filename=f"{index}.txt", source=SessionFileSource.CHAT
        )
        for index in range(SESSION_FILE_LIST_MAX_FILES + 1 if chat.many_files else 1)
    ]
    setup.approval_mode = ApprovalMode.INTERACTIVE
    setup.connector_tools = True
    setup.search_past_chats = True
    setup.chat_skills = chat.skills
    setup.skill_authoring = True
    setup.sandbox_tools = sandbox
    setup.vm_chat_files = []
    setup.copy_vm_chat_files = False
    setup.request_rebuild = False
    setup.browser_target = (
        BrowserTarget.CHROME
        if chat.chrome_connected
        else BrowserTarget.SANDBOX
        if sandbox
        else None
    )
    mcp_tools: list[Tool] = [
        FakeMCPTool(
            action,
            echo,
            {"type": "object"},
            server=server,
            server_description=f"The {server} app.",
            integration_id=integration_id,
            action_id=integration_id * 100 + action_id,
        )
        for integration_id, (server, actions) in enumerate(
            chat.integrations.items(), start=1
        )
        for action_id, action in enumerate(actions)
    ]
    with _no_database(mcp_tools):
        tools, _, _ = execution.construct_chat_tools(
            setup, user, 0, CancellationSignal(), False
        )
        feature = ChatFeature(
            messages=[],
            tools=tools,
            code_mode=True,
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
            llm=llm,
            create_subagent=lambda: pytest.fail("No agent starts"),
            question_tool=lambda shape: QuestionTool(
                shape, tenant_id="t", chat_session_id=uuid4(), response_id=1
            ),
            schedule_tools=execution._schedule_tools(setup, user),
            chat_skills=chat.skills,
        )
    return {
        tool.name: tool.model_tool_definition().model_dump_json()
        for tool in feature.application_tools
    }


@pytest.mark.parametrize("sandbox", [False, True])
@pytest.mark.parametrize("family", list(ToolFamily))
def test_direct_tool_definitions_stay_the_same_while_the_chat_changes(
    family: ToolFamily, sandbox: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Integrations connect and disconnect, their actions change, the chat
    gets files, Chrome connects and disconnects, and the user gets a first
    skill: the direct tools and the run tool's description stay the same,
    byte for byte. ACCEPTED_EXCEPTIONS stay fixed here."""
    monkeypatch.setattr(execution, "CODE_MODE_ENABLED", True)
    user = User(id=uuid4())
    chat_session_id = str(uuid4())

    first, *others = [
        _definitions(chat, family, sandbox, user, chat_session_id) for chat in STATES
    ]

    for chat, other in zip(STATES[1:], others, strict=True):
        assert list(other) == list(first), chat
        assert [name for name in first if other[name] != first[name]] == [], chat
