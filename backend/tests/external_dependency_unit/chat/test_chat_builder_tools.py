"""The builder tools through real chat turns with a scripted model: which
turns offer them, what a call refuses before any card, and how the approval
card's decision saves and what the agent reads after it."""

import json
from collections.abc import Generator, Mapping
from threading import Lock
from uuid import UUID, uuid4

import pytest
from fastapi import Request
from pydantic import JsonValue
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from onyx.agents.tools import ToolInvocation
from onyx.chat.execution import chat_turn_work
from onyx.chat.process_message import handle_stream_message_objects
from onyx.configs.constants import DEFAULT_PERSONA_ID
from onyx.db.chat import delete_messages_and_files_from_chat_session
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import PluginInstallationPolicy
from onyx.db.models import (
    ApprovalRequest,
    ChatSession,
    Integration,
    ScheduledTask,
    User,
)
from onyx.db.plugin import get_user_uploads_id, plugin_name_taken
from onyx.db.scheduled_task import create_scheduled_task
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
from onyx.server.features.action_policies.models import ApprovalChoice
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
from onyx.tools.constants import (
    BUILDER_LOOKUP_TOOL_NAME,
    SCHEDULED_TASK_SAVE_TOOL_NAME,
    SKILL_SAVE_TOOL_NAME,
)
from onyx.tools.models import ToolCallException, ToolContext
from onyx.tools.tool_implementations.builder.base import BuilderTool
from onyx.tools.tool_implementations.builder.lookup_tool import BuilderLookupTool
from onyx.tools.tool_implementations.builder.skill_save_tool import SkillSaveTool
from onyx.tools.tool_implementations.builder.task_save_tool import (
    ScheduledTaskSaveTool,
)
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

BUILDER_TOOL_NAMES = {
    BUILDER_LOOKUP_TOOL_NAME,
    SKILL_SAVE_TOOL_NAME,
    SCHEDULED_TASK_SAVE_TOOL_NAME,
}
_NO_HEADERS = Request({"type": "http", "headers": []})
SKILL_MD = "---\nname: {name}\ndescription: Write the weekly report.\n---\n\nSteps.\n"


def _skill(name: str = "weekly-report") -> dict[str, JsonValue]:
    return {"files": {"SKILL.md": SKILL_MD.format(name=name)}}


# Tokyo has no daylight saving time, so 08:00 there is always 23:00 UTC the
# day before.
TASK: dict[str, JsonValue] = {
    "name": "Morning digest",
    "prompt": "Summarize my new tickets.",
    "editor_mode": "daily_weekly",
    "editor_payload": {"time_of_day": "08:00", "weekdays": [1, 2, 3, 4, 5]},
    "timezone": "Asia/Tokyo",
}


class Saver:
    """The model makes one call, then answers "done" with its result."""

    def __init__(self, name: str | None, arguments: dict[str, JsonValue]) -> None:
        self.name = name
        self.arguments = arguments
        self.requests: list[GenerationRequest] = []
        self._lock = Lock()

    def generate(
        self, request: GenerationRequest, _signal: CancellationSignal
    ) -> AssistantMessage:
        with self._lock:
            self.requests.append(request)
        if self.name is None or isinstance(request.messages[-1], ToolResultMessage):
            return AssistantMessage(content=[TextContent(text="done")])
        return AssistantMessage(
            content=[ToolCall(id="save", name=self.name, arguments=self.arguments)]
        )

    def offered(self) -> set[str]:
        return {tool.name for tool in self.requests[0].tools} & BUILDER_TOOL_NAMES

    def result(self) -> str:
        result = self.requests[-1].messages[-1]
        assert isinstance(result, ToolResultMessage)
        return result.text


class BuilderChat:
    def __init__(self, user: User, other: User, chat_session_id: UUID) -> None:
        self.user = user
        self.other = other
        self.chat_session_id = chat_session_id
        self.integration_ids: list[int] = []

    def integration(self, db_session: Session, server_url: str) -> Integration:
        integration, _ = make_mcp_integration(db_session, server_url=server_url)
        self.integration_ids.append(integration.id)
        give_access(
            db_session,
            [integration],
            installation_policy=PluginInstallationPolicy.DEFAULT,
        )
        db_session.commit()
        return integration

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

    def requests(self) -> list[ApprovalRequest]:
        with get_session_with_current_tenant() as session:
            return list(
                session.scalars(
                    select(ApprovalRequest).where(
                        ApprovalRequest.chat_session_id == self.chat_session_id
                    )
                )
            )

    def decide(self, approval_id: UUID, decision: ApprovalChoice) -> None:
        with get_session_with_current_tenant() as session:
            decide_approval(
                approval_id=approval_id,
                body=ChatApprovalDecisionRequest(decision=decision),
                request=_NO_HEADERS,
                user=self.user,
                db_session=session,
            )
        assert chat_turn_work.wait_idle(timeout=30)


@pytest.fixture
def chat(
    db_session: Session, make_test_user: MakeTestUser
) -> Generator[BuilderChat, None, None]:
    snapshot = snapshot_skill_tables(db_session)
    user = make_test_user("builder_tools")
    other = make_test_user("builder_tools_other")
    session = ChatSession(
        id=uuid4(),
        user_id=user.id,
        persona_id=DEFAULT_PERSONA_ID,
        description="builder tools",
    )
    db_session.add(session)
    db_session.commit()
    chat_id = session.id
    builder_chat = BuilderChat(user, other, chat_id)
    try:
        yield builder_chat
    finally:
        try:
            assert chat_turn_work.wait_idle(timeout=30)
        finally:
            db_session.rollback()
            delete_messages_and_files_from_chat_session(chat_id, db_session)
            db_session.execute(
                delete(ScheduledTask).where(
                    ScheduledTask.user_id.in_([user.id, other.id])
                )
            )
            restore_skill_tables(db_session, snapshot)
            db_session.commit()
            delete_integrations(db_session, builder_chat.integration_ids)


def _run(
    tool: BuilderTool, arguments: Mapping[str, JsonValue], approved: bool = False
) -> ToolResult:
    result = tool._run(
        ToolInvocation(
            call_id="c",
            arguments=dict(arguments),
            cancellation=CancellationSignal(),
            update=lambda _progress: None,
            approved=approved,
        ),
        ToolContext(),
    )
    assert isinstance(result, ToolResult)
    return result


def _refusal(tool: BuilderTool, arguments: Mapping[str, JsonValue]) -> list[dict]:
    """The errors of a call that gets no card and saves nothing."""
    assert tool.approval_details(dict(arguments)) is None
    with pytest.raises(ToolCallException) as refused:
        _run(tool, arguments, approved=True)
    body = json.loads(refused.value.llm_facing_message)
    assert body["outcome"] == "invalid"
    return body["errors"]


def _refused(errors: list[dict], says: str, field: str | None = None) -> None:
    assert any(
        says in error["message"] and error.get("field") == field for error in errors
    ), errors


def _saved_skill(user: User, name: str) -> bool:
    with get_session_with_current_tenant() as session:
        uploads_id = get_user_uploads_id(user.id, session)
        return uploads_id is not None and plugin_name_taken(uploads_id, name, session)


@pytest.mark.parametrize("person", [True, False])
def test_only_a_chat_with_a_person_offers_the_builder_tools(
    chat: BuilderChat, monkeypatch: pytest.MonkeyPatch, person: bool
) -> None:
    model = Saver(None, {})
    chat.start(
        monkeypatch,
        model,
        ApprovalMode.INTERACTIVE if person else ApprovalMode.NO_APPROVER,
    )
    assert model.offered() == (BUILDER_TOOL_NAMES if person else set())


@pytest.mark.parametrize(
    ("files", "says", "file"),
    [
        (
            {"weekly/SKILL.md": SKILL_MD.format(name="weekly")},
            "move or drop",
            "weekly/SKILL.md",
        ),
        (
            {"SKILL.md": SKILL_MD.format(name="a"), "x.md.template": "t"},
            "templates",
            None,
        ),
        (
            {"SKILL.md": "---\nname: Bad Name\ndescription: d\n---\nx"},
            "'name'",
            None,
        ),
        (
            {"SKILL.md": SKILL_MD.format(name="a"), "big.txt": "x" * (1024 * 1024)},
            "at most 100 files",
            None,
        ),
        (
            {
                "plugin.json": '{"name": "triage"}',
                "skills/triage/SKILL.md": SKILL_MD.format(name="triage"),
                "commands/run.md": "run",
            },
            "'commands'",
            None,
        ),
        (
            {
                "plugin.json": '{"name": "triage"}',
                ".mcp.json": json.dumps(
                    {
                        "mcpServers": {
                            "z": {"type": "http", "url": "https://x.example/mcp"}
                        }
                    }
                ),
            },
            'builder_lookup(kind="integrations")',
            ".mcp.json",
        ),
    ],
    ids=[
        "wrapper_folder",
        "template",
        "frontmatter",
        "too_large",
        "unused_commands",
        "unknown_mcp_url",
    ],
)
def test_skill_save_refuses_what_a_save_would_change(
    chat: BuilderChat, files: dict[str, str], says: str, file: str | None
) -> None:
    errors = _refusal(SkillSaveTool(chat.user), {"files": files})
    assert any(
        says in error["message"] and error.get("file") == file for error in errors
    ), errors


def test_skill_save_refuses_taken_and_reserved_names(
    chat: BuilderChat, db_session: Session
) -> None:
    make_skill(db_session, name="taken-name", author_user_id=chat.user.id)
    db_session.commit()
    tool = SkillSaveTool(chat.user)
    _refused(_refusal(tool, _skill("taken-name")), "already has a skill", "name")
    _refused(_refusal(tool, _skill("pptx")), "is reserved")


def test_scheduled_task_save_refusals(chat: BuilderChat, db_session: Session) -> None:
    other_task = create_scheduled_task(
        db_session=db_session,
        user_id=chat.other.id,
        name="theirs",
        prompt="p",
        cron_expression="0 9 * * *",
        editor_mode="daily_weekly",
    )
    db_session.commit()
    tool = ScheduledTaskSaveTool(chat.user)
    _refused(
        _refusal(tool, {**TASK, "editor_mode": "advanced", "editor_payload": {}}),
        "",
        "editor_mode",
    )
    _refused(_refusal(tool, {**TASK, "timezone": "Mars/Base"}), "IANA", "timezone")
    _refused(_refusal(tool, {**TASK, "editor_mode": None}), "together", "editor_mode")
    _refused(_refusal(tool, {"task_id": str(other_task.id), "name": "x"}), "not found")
    link = {"integration_id": 987654321, "action_settings": {"default": "allow"}}
    _refused(
        _refusal(tool, {**TASK, "integrations": [link]}),
        "only the user can set allow",
        "integrations",
    )
    link = {"integration_id": 987654321, "action_settings": {"default": "ask"}}
    _refused(
        _refusal(tool, {**TASK, "integrations": [link]}),
        'builder_lookup(kind="integrations")',
        "integrations",
    )
    _refused(_refusal(tool, {**TASK, "prompt": ""}), "", "prompt")


def test_lookup_lists_only_the_users_tasks_and_hides_credential_urls(
    chat: BuilderChat, db_session: Session
) -> None:
    mine = create_scheduled_task(
        db_session=db_session,
        user_id=chat.user.id,
        name="mine",
        prompt="my prompt",
        cron_expression="0 9 * * *",
        editor_mode="daily_weekly",
    )
    create_scheduled_task(
        db_session=db_session,
        user_id=chat.other.id,
        name="theirs",
        prompt="p",
        cron_expression="0 9 * * *",
        editor_mode="daily_weekly",
    )
    db_session.commit()
    tool = BuilderLookupTool(chat.user)
    [task] = json.loads(_run(tool, {"kind": "tasks"}).content)
    assert (task["id"], task["prompt"]) == (str(mine.id), "my prompt")

    host = f"https://{uuid4().hex[:8]}.example.com/mcp"
    plain = chat.integration(db_session, host)
    secret = chat.integration(db_session, f"{host}?api_key=1")
    views = json.loads(_run(tool, {"kind": "integrations"}).content)
    urls = {view["id"]: view.get("server_url") for view in views}
    assert (urls[plain.id], urls[secret.id]) == (host, None)


def test_a_valid_call_saves_nothing_without_approval(chat: BuilderChat) -> None:
    with pytest.raises(ToolCallException, match="Call again"):
        _run(SkillSaveTool(chat.user), _skill())
    assert not _saved_skill(chat.user, "weekly-report")


def test_an_approved_skill_saves_and_the_agent_reads_it(
    chat: BuilderChat, monkeypatch: pytest.MonkeyPatch
) -> None:
    model = Saver(SKILL_SAVE_TOOL_NAME, _skill())
    packets = chat.start(monkeypatch, model)
    [card] = [packet for packet in packets if isinstance(packet, ToolApprovalRequest)]
    assert not card.can_approve_for_chat
    assert card.arguments == {"SKILL.md": SKILL_MD.format(name="weekly-report")}
    assert not _saved_skill(chat.user, "weekly-report")

    # A chat approval counts once: the next save asks again.
    [request] = chat.requests()
    chat.decide(request.id, ApprovalChoice.APPROVE_SESSION)
    result = json.loads(model.result())
    assert (result["outcome"], result["name"]) == ("saved", "weekly-report")
    assert _saved_skill(chat.user, "weekly-report")

    second = Saver(SKILL_SAVE_TOOL_NAME, _skill("monthly-report"))
    chat.start(monkeypatch, second)
    assert len(chat.requests()) == 2
    assert not _saved_skill(chat.user, "monthly-report")


def test_a_rejected_save_saves_nothing(
    chat: BuilderChat, monkeypatch: pytest.MonkeyPatch
) -> None:
    model = Saver(SKILL_SAVE_TOOL_NAME, _skill())
    chat.start(monkeypatch, model)
    [request] = chat.requests()
    chat.decide(request.id, ApprovalChoice.REJECT)
    assert "rejected" in model.result()
    assert not _saved_skill(chat.user, "weekly-report")


def test_a_name_taken_after_the_card_reaches_the_agent(
    chat: BuilderChat, monkeypatch: pytest.MonkeyPatch, db_session: Session
) -> None:
    model = Saver(SKILL_SAVE_TOOL_NAME, _skill())
    chat.start(monkeypatch, model)
    make_skill(db_session, name="weekly-report", author_user_id=chat.user.id)
    db_session.commit()
    [request] = chat.requests()
    chat.decide(request.id, ApprovalChoice.APPROVE_ONCE)
    result = json.loads(model.result())
    assert result["outcome"] == "invalid"
    _refused(result["errors"], "already has a skill", "name")


def test_an_approved_task_saves_in_utc(
    chat: BuilderChat, monkeypatch: pytest.MonkeyPatch, db_session: Session
) -> None:
    model = Saver(SCHEDULED_TASK_SAVE_TOOL_NAME, TASK)
    packets = chat.start(monkeypatch, model)
    [card] = [packet for packet in packets if isinstance(packet, ToolApprovalRequest)]
    assert card.arguments["Schedule"] == (
        "At 08:00 AM, only on Monday, Tuesday, Wednesday, Thursday, and Friday "
        "(Asia/Tokyo)"
    )
    [request] = chat.requests()
    chat.decide(request.id, ApprovalChoice.APPROVE_ONCE)
    result = json.loads(model.result())
    assert result["outcome"] == "saved"
    task = db_session.get_one(ScheduledTask, UUID(result["id"]))
    assert (task.name, task.cron_expression) == ("Morning digest", "0 23 * * 0,1,2,3,4")

    pause = Saver(
        SCHEDULED_TASK_SAVE_TOOL_NAME, {"task_id": str(task.id), "status": "paused"}
    )
    chat.start(monkeypatch, pause)
    request = next(row for row in chat.requests() if row.decision is None)
    chat.decide(request.id, ApprovalChoice.APPROVE_ONCE)
    assert json.loads(pause.result())["status"] == "PAUSED"
