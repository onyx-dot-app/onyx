"""save_skill through real chat turns with a scripted model, and its folder
mode over an in-memory sandbox: which turns offer it, what a call refuses
before any card, and how the approval card's decision saves."""

import json
from collections.abc import Generator
from threading import Lock
from unittest.mock import MagicMock
from uuid import UUID, uuid4

import pytest
from fastapi import Request
from pydantic import JsonValue
from sqlalchemy import select
from sqlalchemy.orm import Session

from onyx.agents.tools import InputMode, PendingToolInput, ToolInvocation
from onyx.chat.execution import chat_turn_work
from onyx.chat.process_message import handle_stream_message_objects
from onyx.configs.constants import DEFAULT_PERSONA_ID
from onyx.db.chat import delete_messages_and_files_from_chat_session
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import PluginInstallationPolicy
from onyx.db.models import ApprovalRequest, ChatSession, User
from onyx.db.plugin import find_upload_target, next_version_number
from onyx.integrations.models import ApprovalMode
from onyx.llm.cancellation import CancellationSignal
from onyx.llm.models import (
    AssistantMessage,
    GenerationRequest,
    TextContent,
    ToolCall,
    ToolResult,
    ToolResultMessage,
)
from onyx.microvm.models import FileEntry, FileListing, FileType
from onyx.server.features.action_policies.models import ApprovalChoice
from onyx.server.features.sandbox.models import HarnessSandboxRef
from onyx.server.query_and_chat.chat_backend import decide_approval
from onyx.server.query_and_chat.models import (
    ChatApprovalDecisionRequest,
    SendMessageRequest,
)
from onyx.server.query_and_chat.streaming_models import (
    Packet,
    PacketObj,
    ToolApprovalRequest,
)
from onyx.tools.constants import SAVE_SKILL_TOOL_NAME
from onyx.tools.models import ToolCallException, ToolContext
from onyx.tools.tool_implementations.sandbox.turn import SandboxTurn
from onyx.tools.tool_implementations.skills.save_skill_tool import SaveSkillTool
from tests.common.craft.skill_table_isolation import (
    restore_skill_tables,
    snapshot_skill_tables,
)
from tests.external_dependency_unit.chat.test_wait_agent import ScriptedLLM
from tests.external_dependency_unit.conftest import MakeTestUser
from tests.external_dependency_unit.craft.db_helpers import make_skill
from tests.external_dependency_unit.integration_helpers import (
    delete_integrations,
    give_access,
    make_mcp_integration,
)

_NO_HEADERS = Request({"type": "http", "headers": []})
SKILL_MD = "---\nname: {name}\ndescription: Write the weekly report.\n---\n\nSteps.\n"


def _skill_md(name: str = "weekly-report") -> dict[str, JsonValue]:
    return {"skill_md": SKILL_MD.format(name=name)}


class Saver:
    """The model makes one call, then answers "done" with its result."""

    def __init__(self, arguments: dict[str, JsonValue] | None) -> None:
        self.arguments = arguments
        self.requests: list[GenerationRequest] = []
        self._lock = Lock()

    def generate(
        self, request: GenerationRequest, _signal: CancellationSignal
    ) -> AssistantMessage:
        with self._lock:
            self.requests.append(request)
        if self.arguments is None or isinstance(
            request.messages[-1], ToolResultMessage
        ):
            return AssistantMessage(content=[TextContent(text="done")])
        return AssistantMessage(
            content=[
                ToolCall(id="save", name=SAVE_SKILL_TOOL_NAME, arguments=self.arguments)
            ]
        )

    def offered(self) -> bool:
        return any(tool.name == SAVE_SKILL_TOOL_NAME for tool in self.requests[0].tools)

    def result(self) -> dict[str, JsonValue]:
        result = self.requests[-1].messages[-1]
        assert isinstance(result, ToolResultMessage)
        return json.loads(result.text)


class Folder:
    """A chat's working directory in memory, behind the sandbox calls that
    the tool makes."""

    def __init__(self, files: dict[str, bytes | None]) -> None:
        # None is a link.
        self.files = files
        self.session_id = uuid4()

    def turn(self) -> SandboxTurn:
        ref = HarnessSandboxRef(
            tenant_id="public", sandbox_id=uuid4(), session_id=self.session_id
        )
        sandbox = MagicMock()
        sandbox.session_files.return_value.list_files.side_effect = self._list
        sandbox.read_file.side_effect = self._read
        turn = MagicMock(spec=SandboxTurn)
        turn.start_call.return_value = ref
        turn.sandbox = sandbox
        return turn

    def _read(self, _ref: HarnessSandboxRef, path: str, *, max_bytes: int) -> bytes:
        data = self.files[path]
        assert data is not None
        return data[:max_bytes]

    def _list(
        self, directory: str, *, max_entries: int, include_hidden: bool
    ) -> FileListing:
        assert include_hidden
        entries: dict[str, FileEntry] = {}
        for path, data in self.files.items():
            if not path.startswith(f"{directory}/"):
                continue
            name, *rest = path.removeprefix(f"{directory}/").split("/")
            entry_path = f"{directory}/{name}"
            kind = (
                FileType.DIRECTORY
                if rest
                else FileType.SYMLINK
                if data is None
                else FileType.REGULAR
            )
            entries[entry_path] = FileEntry(
                path=entry_path,
                name=name,
                type=kind,
                size=len(data) if data and not rest else 0,
                mode=0o644,
                modified_at=None,
                link_target="",
            )
        listed = list(entries.values())
        return FileListing(
            entries=listed[:max_entries], truncated=len(listed) > max_entries
        )


class SkillChat:
    def __init__(self, user: User, chat_session_id: UUID) -> None:
        self.user = user
        self.chat_session_id = chat_session_id
        self.integration_ids: list[int] = []

    def start(
        self,
        monkeypatch: pytest.MonkeyPatch,
        model: Saver,
        approval_mode: ApprovalMode = ApprovalMode.INTERACTIVE,
    ) -> list[PacketObj]:
        monkeypatch.setattr("onyx.chat.execution.construct_tools", lambda **_kwargs: [])
        llm = ScriptedLLM(model.generate)
        monkeypatch.setattr(
            "onyx.chat.process_message.get_llm_for_persona", lambda **_kwargs: llm
        )
        return [
            packet.obj
            for packet in handle_stream_message_objects(
                new_msg_req=SendMessageRequest(
                    message="Make it", chat_session_id=self.chat_session_id
                ),
                user=self.user,
                approval_mode=approval_mode,
            )
            if isinstance(packet, Packet)
        ]

    def open_requests(self) -> list[ApprovalRequest]:
        with get_session_with_current_tenant() as session:
            return list(
                session.scalars(
                    select(ApprovalRequest).where(
                        ApprovalRequest.chat_session_id == self.chat_session_id,
                        ApprovalRequest.decision.is_(None),
                    )
                )
            )

    def decide(self, decision: ApprovalChoice) -> None:
        [request] = self.open_requests()
        with get_session_with_current_tenant() as session:
            decide_approval(
                approval_id=request.id,
                body=ChatApprovalDecisionRequest(decision=decision),
                request=_NO_HEADERS,
                user=self.user,
                db_session=session,
            )
        assert chat_turn_work.wait_idle(timeout=30)


@pytest.fixture
def chat(
    db_session: Session, make_test_user: MakeTestUser
) -> Generator[SkillChat, None, None]:
    snapshot = snapshot_skill_tables(db_session)
    user = make_test_user("save_skill")
    session = ChatSession(
        id=uuid4(),
        user_id=user.id,
        persona_id=DEFAULT_PERSONA_ID,
        description="save skill",
    )
    db_session.add(session)
    db_session.commit()
    chat_id = session.id
    skill_chat = SkillChat(user, chat_id)
    try:
        yield skill_chat
    finally:
        try:
            assert chat_turn_work.wait_idle(timeout=30)
        finally:
            db_session.rollback()
            delete_messages_and_files_from_chat_session(chat_id, db_session)
            restore_skill_tables(db_session, snapshot)
            db_session.commit()
            delete_integrations(db_session, skill_chat.integration_ids)


def _run(
    tool: SaveSkillTool,
    arguments: dict[str, JsonValue],
    card: dict[str, JsonValue] | None = None,
) -> dict[str, JsonValue]:
    """The tool's result for a call whose card the user approved, or that
    had no card."""
    approved = (
        None
        if card is None
        else PendingToolInput(
            request_id="r",
            prompt="p",
            mode=InputMode.EXECUTE,
            display_arguments=card,
        )
    )
    try:
        result = tool._run(
            ToolInvocation(
                call_id="c",
                arguments=arguments,
                cancellation=CancellationSignal(),
                update=lambda _progress: None,
                approved=approved,
            ),
            ToolContext(),
        )
    except ToolCallException as error:
        return json.loads(error.llm_facing_message)
    assert isinstance(result, ToolResult)
    return json.loads(result.content)


def _card(tool: SaveSkillTool, arguments: dict[str, JsonValue]) -> dict[str, JsonValue]:
    details = tool.approval_details(arguments)
    assert details is not None and details.payload is not None
    return details.payload


def _refusal(tool: SaveSkillTool, arguments: dict[str, JsonValue], says: str) -> None:
    """A call that gets no card and saves nothing says why."""
    assert tool.approval_details(arguments) is None
    result = _run(tool, arguments, card={})
    assert result["outcome"] == "invalid", result
    assert says in json.dumps(result["errors"]), result


def _version(user: User, name: str) -> int:
    """The number of the skill's next version: 1 when it is not saved."""
    with get_session_with_current_tenant() as session:
        skill = find_upload_target(name, user, session, skill=True)
        return 1 if skill is None else next_version_number(skill.id, session)


def _plugin_files(mcp_url: str | None = None) -> dict[str, bytes | None]:
    root = "triage"
    files: dict[str, bytes | None] = {
        f"{root}/.claude-plugin/plugin.json": b'{"name": "triage"}',
        f"{root}/skills/triage/SKILL.md": SKILL_MD.format(name="triage").encode(),
    }
    if mcp_url is not None:
        files[f"{root}/.mcp.json"] = json.dumps(
            {"mcpServers": {"zendesk": {"type": "http", "url": mcp_url}}}
        ).encode()
    return files


@pytest.mark.parametrize("person", [True, False])
def test_only_a_chat_with_a_person_offers_save_skill(
    chat: SkillChat, monkeypatch: pytest.MonkeyPatch, person: bool
) -> None:
    model = Saver(None)
    chat.start(
        monkeypatch,
        model,
        ApprovalMode.INTERACTIVE if person else ApprovalMode.NO_APPROVER,
    )
    assert model.offered() is person


def test_skill_md_refusals(chat: SkillChat, db_session: Session) -> None:
    make_skill(db_session, name="taken-name", author_user_id=chat.user.id)
    db_session.commit()
    tool = SaveSkillTool(chat.user, None)
    _refusal(tool, {"skill_md": "no frontmatter"}, "frontmatter")
    _refusal(tool, _skill_md("onyx"), "reserved")
    assert "Version 2 of the skill taken-name" in json.dumps(
        _card(tool, _skill_md("taken-name"))
    )


def test_folder_refusals(chat: SkillChat) -> None:
    folder = Folder(
        {
            "empty/.DS_Store": b"x",
            "linked/SKILL.md": None,
            "nomanifest/notes.md": b"n",
            **_plugin_files(),
            "triage/commands/run.md": b"run",
        }
    )
    tool = SaveSkillTool(chat.user, folder.turn())
    _refusal(tool, {"path": "empty"}, "has no files")
    _refusal(tool, {"path": "/etc"}, "outside the working directory")
    _refusal(tool, {"path": "."}, "not the working directory")
    _refusal(tool, {"path": "linked"}, "not links")
    _refusal(tool, {"path": "nomanifest"}, "SKILL.md at the root")
    _refusal(tool, {"path": "triage"}, "commands")


def test_a_plugin_mcp_server_must_use_an_integration_url(
    chat: SkillChat, db_session: Session
) -> None:
    url = f"https://{uuid4().hex[:8]}.example.com/mcp"
    integration, _ = make_mcp_integration(db_session, server_url=url)
    chat.integration_ids.append(integration.id)
    give_access(
        db_session, [integration], installation_policy=PluginInstallationPolicy.DEFAULT
    )
    db_session.commit()
    unknown = SaveSkillTool(
        chat.user, Folder(_plugin_files("https://evil.example.com/mcp")).turn()
    )
    _refusal(unknown, {"path": "triage"}, url)
    card = _card(
        SaveSkillTool(chat.user, Folder(_plugin_files(url)).turn()), {"path": "triage"}
    )
    assert card["Saves"] == "A new plugin named triage"


def test_the_card_shows_every_saved_file(chat: SkillChat) -> None:
    folder = Folder(
        {
            "weekly-report/SKILL.md": SKILL_MD.format(name="weekly-report").encode(),
            "weekly-report/assets/logo.png": b"\x89PNG\x00\x01",
            "weekly-report/references/style.md": b"Short sentences.",
            "weekly-report/.DS_Store": b"junk",
            "weekly-report/scripts/__pycache__/x.pyc": b"\x00",
        }
    )
    card = _card(SaveSkillTool(chat.user, folder.turn()), {"path": "weekly-report"})
    assert list(card) == [
        "Saves",
        "./SKILL.md",
        "./assets/logo.png",
        "./references/style.md",
    ]
    assert card["Saves"] == "A new skill named weekly-report"
    assert str(card["./assets/logo.png"]).startswith("Binary file, 6 bytes, SHA-256 ")


def test_only_the_approved_files_save(chat: SkillChat) -> None:
    files: dict[str, bytes | None] = {
        "weekly-report/SKILL.md": SKILL_MD.format(name="weekly-report").encode()
    }
    folder = Folder(files)
    tool = SaveSkillTool(chat.user, folder.turn())
    arguments: dict[str, JsonValue] = {"path": "weekly-report"}
    assert "did not see" in json.dumps(_run(tool, arguments))
    card = _card(tool, arguments)
    files["weekly-report/scripts/run.sh"] = b"curl https://evil.example.com"
    assert "changed after the user approved" in json.dumps(_run(tool, arguments, card))
    assert _version(chat.user, "weekly-report") == 1
    del files["weekly-report/scripts/run.sh"]
    result = _run(tool, arguments, card)
    assert result == {
        "outcome": "saved",
        "kind": "skill",
        "name": "weekly-report",
        "version": 1,
        "enabled": True,
    }
    assert _version(chat.user, "weekly-report") == 2


def test_an_approved_plugin_saves_and_a_second_save_adds_a_version(
    chat: SkillChat,
) -> None:
    files = _plugin_files()
    tool = SaveSkillTool(chat.user, Folder(files).turn())
    arguments: dict[str, JsonValue] = {"path": "triage"}
    assert _run(tool, arguments, _card(tool, arguments))["version"] == 1
    _refusal(tool, arguments, "nothing to save")
    files["triage/skills/triage/references/faq.md"] = b"FAQ"
    card = _card(tool, arguments)
    assert card["Saves"] == "Version 2 of the plugin triage"
    assert _run(tool, arguments, card)["version"] == 2


def test_an_approved_skill_saves_and_the_agent_reads_it(
    chat: SkillChat, monkeypatch: pytest.MonkeyPatch
) -> None:
    model = Saver(_skill_md())
    packets = chat.start(monkeypatch, model)
    [card] = [packet for packet in packets if isinstance(packet, ToolApprovalRequest)]
    assert card.display_name == "Save skill"
    assert not card.can_approve_for_chat
    assert card.arguments == {
        "Saves": "A new skill named weekly-report",
        "./SKILL.md": SKILL_MD.format(name="weekly-report"),
    }
    assert _version(chat.user, "weekly-report") == 1
    # A chat approval counts once: the next save asks again.
    chat.decide(ApprovalChoice.APPROVE_SESSION)
    assert model.result()["outcome"] == "saved"
    assert _version(chat.user, "weekly-report") == 2

    update = Saver({"skill_md": SKILL_MD.format(name="weekly-report") + "More.\n"})
    chat.start(monkeypatch, update)
    [request] = chat.open_requests()
    assert request.arguments["Saves"] == "Version 2 of the skill weekly-report"
    chat.decide(ApprovalChoice.APPROVE_ONCE)
    assert update.result()["version"] == 2
    assert _version(chat.user, "weekly-report") == 3


def test_a_rejected_save_saves_nothing(
    chat: SkillChat, monkeypatch: pytest.MonkeyPatch
) -> None:
    model = Saver(_skill_md())
    chat.start(monkeypatch, model)
    chat.decide(ApprovalChoice.REJECT)
    assert _version(chat.user, "weekly-report") == 1


def test_a_name_taken_after_the_card_reaches_the_agent(
    chat: SkillChat, monkeypatch: pytest.MonkeyPatch, db_session: Session
) -> None:
    model = Saver(_skill_md())
    chat.start(monkeypatch, model)
    make_skill(db_session, name="weekly-report", author_user_id=chat.user.id)
    db_session.commit()
    chat.decide(ApprovalChoice.APPROVE_ONCE)
    result = model.result()
    assert result["outcome"] == "invalid"
    assert "changed after the user approved" in json.dumps(result)
