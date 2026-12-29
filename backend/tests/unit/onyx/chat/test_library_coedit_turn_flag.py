"""The Library tools of a turn (ChatTurnSetup.library_coedit), in its tool
list and the reserved-token estimate."""

from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import uuid4

import pytest

from onyx.chat import execution, prompt_utils
from onyx.db.models import User
from onyx.integrations.models import ApprovalMode
from onyx.llm.model_capabilities import ToolFamily
from onyx.tools.models import DIRECT_CALL, CodeModeExposure
from onyx.tools.ordering import ToolRank
from onyx.tools.tool_implementations.sandbox import turn as turn_module
from onyx.tools.tool_implementations.sandbox.sandbox_tools import (
    DOCUMENT_TOOLS,
    SANDBOX_TOOLS,
    LibraryEditTool,
    LibraryListTool,
    LibraryReadTool,
    LibraryWriteTool,
    SandboxTool,
)

pytestmark = pytest.mark.usefixtures("library_enabled")


def _setup(
    monkeypatch: pytest.MonkeyPatch,
    family: ToolFamily,
    *,
    sandbox: bool,
    coedit: bool,
    mode: ApprovalMode = ApprovalMode.INTERACTIVE,
) -> MagicMock:
    monkeypatch.setattr(execution, "construct_tools", lambda **_: [])
    for name in ("SearchToolConfig", "CustomToolConfig", "FileReaderToolConfig"):
        monkeypatch.setattr(execution, name, MagicMock())
    monkeypatch.setattr(execution, "session_files_fit_in_prompt", lambda _f: True)
    monkeypatch.setattr(execution, "get_current_tenant_id", lambda: "public")
    monkeypatch.setattr(execution, "_plugin_hook_attacher", lambda *_a: None)
    # A turn with a VM takes a copy generation from the cache.
    monkeypatch.setattr(turn_module, "get_cache_backend", MagicMock())
    llm = SimpleNamespace(
        config=SimpleNamespace(tool_family=family, supports_tools=True)
    )
    setup = MagicMock()
    setup.responses = [SimpleNamespace(llm=llm, message_id=1)]
    setup.search_past_chats = False
    setup.has_chat_skills = False
    setup.skill_authoring = False
    setup.search_only = False
    setup.sandbox_tools = sandbox
    setup.library_coedit = coedit
    setup.browser_target = None
    setup.vm_chat_files = []
    setup.copy_vm_chat_files = False
    setup.request_rebuild = False
    setup.chat_session_id = uuid4()
    setup.approval_mode = mode
    return setup


@pytest.mark.parametrize("family", [ToolFamily.CLAUDE, ToolFamily.OPENAI])
@pytest.mark.parametrize("mode", list(ApprovalMode))
def test_a_sandbox_turn_gets_the_document_tools(
    monkeypatch: pytest.MonkeyPatch,
    family: ToolFamily,
    mode: ApprovalMode,
) -> None:
    setup = _setup(monkeypatch, family, sandbox=True, coedit=True, mode=mode)
    user = User(id=uuid4(), email="coedit@example.com")
    tools, turn, _ = execution.construct_chat_tools(setup, user, 0, MagicMock(), False)
    assert turn is not None
    # Only an interactive run can ask the user for an approval.
    assert turn.can_ask is (mode is ApprovalMode.INTERACTIVE)
    names = [tool.name for tool in tools]
    assert LibraryEditTool.NAME in names


@pytest.mark.parametrize("family", [ToolFamily.CLAUDE, ToolFamily.OPENAI])
def test_a_turn_with_no_library_access_gets_only_the_vm_tools(
    monkeypatch: pytest.MonkeyPatch, family: ToolFamily
) -> None:
    """A token with only WRITE_CHAT cannot reach the Library over the API."""
    setup = _setup(monkeypatch, family, sandbox=True, coedit=False)
    setup.library_access = False
    user = User(id=uuid4(), email="scoped@example.com")
    tools, _, _ = execution.construct_chat_tools(setup, user, 0, MagicMock(), False)
    assert any(tool.rank is ToolRank.FILE_EDIT for tool in tools)
    assert not [tool.name for tool in tools if tool.rank is ToolRank.PUBLISHED_FILES]


@pytest.mark.parametrize("family", [ToolFamily.CLAUDE, ToolFamily.OPENAI])
@pytest.mark.parametrize("coedit", [False, True])
def test_a_turn_without_a_vm_gets_only_the_document_tools(
    monkeypatch: pytest.MonkeyPatch, family: ToolFamily, coedit: bool
) -> None:
    setup = _setup(monkeypatch, family, sandbox=False, coedit=coedit)
    user = User(id=uuid4(), email="documents@example.com")
    tools, turn, _ = execution.construct_chat_tools(setup, user, 0, MagicMock(), False)
    # No sandbox turn: nothing ends it and no command hook runs in it.
    assert turn is None
    library = [tool for tool in tools if isinstance(tool, SandboxTool)]
    assert [tool.name for tool in library] == (
        [
            LibraryListTool.NAME,
            LibraryReadTool.NAME,
            LibraryEditTool.NAME,
            LibraryWriteTool.NAME,
        ]
        if coedit
        else []
    )
    for tool in library:
        assert tool.turn.vm is False
    # The same exposure as in a turn with a VM, so the prompt cache holds.
    assert {tool.name: tool.code_mode_exposure for tool in library} == (
        {
            LibraryListTool.NAME: CodeModeExposure.DIRECT,
            LibraryReadTool.NAME: CodeModeExposure.DIRECT,
            LibraryEditTool.NAME: CodeModeExposure.IMMEDIATE,
            LibraryWriteTool.NAME: CodeModeExposure.DIRECT,
        }
        if coedit
        else {}
    )


def _reserved(family: ToolFamily, coedit: bool, *, sandbox: bool) -> int:
    return prompt_utils.calculate_reserved_tokens(
        MagicMock(), "", "", len, family, sandbox, None, library_coedit=coedit
    )


@pytest.mark.parametrize("family", [ToolFamily.CLAUDE, ToolFamily.OPENAI])
def test_reserved_tokens_count_the_sandbox_and_document_tools(
    family: ToolFamily,
) -> None:
    sandbox = SANDBOX_TOOLS[family]
    texts = [
        tool.describe_in(sandbox.shell, DIRECT_CALL) for tool in sandbox.turn_tools
    ]
    # The sandbox also adds its guidance to the system prompt.
    assert _reserved(family, True, sandbox=True) - _reserved(
        family, False, sandbox=False
    ) >= sum(map(len, texts)) + len(texts)


@pytest.mark.parametrize("family", [ToolFamily.CLAUDE, ToolFamily.OPENAI])
def test_reserved_tokens_count_the_document_tools_without_a_vm(
    family: ToolFamily,
) -> None:
    sandbox = SANDBOX_TOOLS[family]
    texts = [tool.describe_in(sandbox.shell, DIRECT_CALL) for tool in DOCUMENT_TOOLS]
    assert _reserved(family, True, sandbox=False) - _reserved(
        family, False, sandbox=False
    ) == sum(map(len, texts)) + len(texts)
