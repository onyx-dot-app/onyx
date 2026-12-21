"""The chat agent manages scheduled tasks through the real chat API, with the
mock LLM calling the tools of each model family: a new task waits for the
user's approval, which the user gives for each task, and the task gets the
chat's time zone and each available integration."""

import json
from collections.abc import Callable, Generator, Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import httpx2
import pytest
from pydantic import JsonValue
from sqlalchemy import delete, select, update
from tenacity import Retrying, retry_if_result, stop_before_delay, wait_fixed

from onyx.agents.models import MessageDelivery
from onyx.agents.tools import ToolInvocation
from onyx.configs.chat_configs import CODE_MODE_ENABLED
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.models import ApprovalRequest, ScheduledTask
from onyx.llm.cancellation import CancellationSignal
from onyx.llm.model_capabilities import ToolFamily
from onyx.llm.models import ToolResult
from onyx.llm.override_models import LLMOverride
from onyx.scheduled_tasks.models import (
    ScheduledTaskCreateApproval,
    ScheduledTaskResumeApproval,
)
from onyx.server.query_and_chat.models import (
    ChatSessionCreationRequest,
    CurrentStreamInfo,
    PendingChatMessageRequest,
    SendMessageRequest,
)
from onyx.server.query_and_chat.streaming_models import (
    AWAITING_USER,
    OverallStop,
    Packet,
    PacketObj,
    ToolApprovalRequest,
)
from onyx.tools.constants import SPAWN_AGENT_TOOL_NAME
from onyx.tools.models import ToolContext
from onyx.tools.tool_implementations.code_mode.models import nested_call_id
from onyx.tools.tool_implementations.code_mode.shapes import (
    CLAUDE_CODE_MODE,
    OPENAI_CODE_MODE,
)
from onyx.tools.tool_implementations.scheduled_tasks.scheduled_task_tools import (
    LIST_MAX_TASKS,
    LIST_PROMPT_MAX_CHARS,
    ScheduledTaskFindTool,
    ScheduledTaskUpdateTool,
)
from onyx.tools.tool_implementations.scheduled_tasks.shapes import (
    SCHEDULE_SHAPES,
    SCHEDULE_TOOL_NAMES,
)
from tests.external_dependency_unit.integration_helpers import (
    delete_integrations,
    give_access,
    make_mcp_integration,
)
from tests.integration.common_utils.constants import API_SERVER_URL
from tests.integration.common_utils.http_client import client
from tests.integration.common_utils.integration_rows import action_ids
from tests.integration.common_utils.managers.chat import ChatSessionManager
from tests.integration.common_utils.managers.mock_llm import (
    MockLLMScript,
    program_call_result,
    tool_call_reply,
)
from tests.integration.common_utils.test_models import DATestLLMProvider, DATestUser
from tests.integration.mock_services.mock_llm_server.models import (
    Reply,
    RequestConditions,
    ToolCall,
)

LA = "America/Los_Angeles"
# Tools that only one family's turns offer. In code mode the scheduled task
# tools are deferred functions, so the shape's wait tool tells the families
# apart.
CLAUDE_TOOLS = (
    [CLAUDE_CODE_MODE.wait_name]
    if CODE_MODE_ENABLED
    else ["CronCreate", "CronList", "CronDelete"]
)
OPENAI_TOOLS = (
    [OPENAI_CODE_MODE.wait_name]
    if CODE_MODE_ENABLED
    else [
        "automations_create",
        "automations_update",
        "automations_peek",
        "automations_run_now",
    ]
)

_task_ids: list[UUID] = []


@pytest.fixture(autouse=True)
def _delete_tasks(_db_access: None) -> Generator[None, None, None]:  # noqa: ARG001
    try:
        yield
    finally:
        if _task_ids:
            with get_session_with_current_tenant() as db_session:
                db_session.execute(
                    delete(ScheduledTask).where(ScheduledTask.id.in_(_task_ids))
                )
                db_session.commit()
            _task_ids.clear()


def _http(streaming_api: str, user: DATestUser) -> httpx2.Client:
    return httpx2.Client(
        base_url=streaming_api, headers=user.headers, cookies=user.cookies, timeout=60
    )


def _packets(response: httpx2.Response) -> Iterator[PacketObj]:
    response.raise_for_status()
    for line in response.iter_lines():
        data = json.loads(line) if line else {}
        if "obj" in data:
            yield Packet.model_validate(data).obj


def _send(
    http: httpx2.Client,
    chat_session_id: UUID,
    message: str,
    *,
    timezone: str = "UTC",
    provider: DATestLLMProvider | None = None,
) -> list[PacketObj]:
    request = SendMessageRequest(
        chat_session_id=chat_session_id,
        message=message,
        timezone=timezone,
        llm_override=LLMOverride(
            model_configuration_id=provider.model_configuration_ids[0]
        )
        if provider
        else None,
    )
    with http.stream(
        "POST", "/chat/send-chat-message", json=request.model_dump(mode="json")
    ) as response:
        return list(_packets(response))


def _decide(
    http: httpx2.Client, chat_session_id: UUID, approval_id: str, decision: str
) -> list[PacketObj]:
    """Decide an approval and read the stream that the decision continues."""
    decided = http.post(
        f"/chat/approvals/{approval_id}/decision", json={"decision": decision}
    )
    decided.raise_for_status()
    stream = CurrentStreamInfo.model_validate(decided.json()["continuation"])
    with http.stream(
        "GET",
        f"/chat/chat-session/{chat_session_id}/resume-stream",
        params={"cursor": 0, "stream_id": stream.stream_id},
    ) as response:
        return list(_packets(response))


def _saved(http: httpx2.Client, chat_session_id: UUID) -> list[PacketObj]:
    detail = http.get(f"/chat/get-chat-session/{chat_session_id}")
    detail.raise_for_status()
    return [
        Packet.model_validate(packet).obj
        for response in detail.json()["packets"]
        for packet in response
    ]


def _stops(packets: list[PacketObj]) -> list[str | None]:
    return [packet.stop_reason for packet in packets if isinstance(packet, OverallStop)]


def _approvals(packets: list[PacketObj]) -> list[ToolApprovalRequest]:
    return [packet for packet in packets if isinstance(packet, ToolApprovalRequest)]


def _result(mock_llm: MockLLMScript, nonce: str, call_id: str) -> str:
    """The result of `call_id` that the model's last request read."""
    result = program_call_result(mock_llm.requests_in(nonce)[-1], call_id)
    assert result is not None
    return result


def _tasks(http: httpx2.Client) -> list[dict[str, Any]]:
    response = http.get("/scheduled-tasks")
    response.raise_for_status()
    return response.json()["items"]


def _task(http: httpx2.Client, task_id: str) -> dict[str, Any]:
    response = http.get(f"/scheduled-tasks/{task_id}")
    response.raise_for_status()
    return response.json()


def _create_task_through_api(http: httpx2.Client, name: str) -> dict[str, Any]:
    response = http.post(
        "/scheduled-tasks",
        json={
            "name": name,
            "prompt": f"Run {name}.",
            "editor_mode": "advanced",
            "editor_payload": {"cron": "0 9 * * *"},
            "timezone": LA,
        },
    )
    response.raise_for_status()
    _task_ids.append(UUID(response.json()["id"]))
    return response.json()


def _set_card_rrule(approval_id: str, rrule: str) -> None:
    """Give the stored approval card another rule, as a card made at another
    time has."""
    with get_session_with_current_tenant() as db_session:
        approval = db_session.get(ApprovalRequest, UUID(approval_id))
        assert approval is not None
        approval.arguments = {**approval.arguments, "rrule": rrule}
        db_session.commit()


def test_cron_create_waits_for_approval_and_uses_the_chat_timezone(
    admin_user: DATestUser,
    mock_llm: MockLLMScript,
    streaming_api: str,
    mock_llm_of_family: Callable[[ToolFamily], DATestLLMProvider | None],
    task_integration: int,
) -> None:
    """A Claude model creates a task with CronCreate. The call waits for an
    approval with the task's card, which offers no approval for the chat, also
    after a reload. After the approval, the task is created in the chat's time
    zone with each available integration on, and a second create in the
    resumed response opens a second card."""
    nonce = uuid4().hex
    prompt = "Summarize my unread email\nPost the summary to the team."
    mock_llm.conversation(
        nonce,
        tool_call_reply(
            ToolCall(
                id="create-1",
                name="CronCreate",
                arguments={"cron": "0 9 * * 1-5", "prompt": prompt},
            ),
            conditions=RequestConditions(
                offers=CLAUDE_TOOLS, does_not_offer=OPENAI_TOOLS
            ),
            shape=CLAUDE_CODE_MODE,
            print_results=True,
        ),
        tool_call_reply(
            ToolCall(
                id="create-2",
                name="CronCreate",
                arguments={"cron": "0 8 * * *", "prompt": "Check the deploy."},
            ),
            conditions=RequestConditions(has_results_for=["create-1"]),
            shape=CLAUDE_CODE_MODE,
            print_results=True,
        ),
        Reply(
            text="Scheduled it.",
            conditions=RequestConditions(has_results_for=["create-2"]),
        ),
        conditions=RequestConditions(prompt_contains=[nonce]),
    )
    provider = mock_llm_of_family(ToolFamily.CLAUDE)
    session = ChatSessionManager.create(user_performing_action=admin_user)
    with _http(streaming_api, admin_user) as http:
        before = {task["id"] for task in _tasks(http)}
        first = _send(
            http,
            session.id,
            f"Every weekday at 9, summarize my email. {nonce}",
            timezone=LA,
            provider=provider,
        )
        assert _stops(first) == [AWAITING_USER]
        [asked] = _approvals(first)
        assert asked.tool_name == "CronCreate"
        assert asked.display_name == "Create automation"
        assert not asked.can_approve_for_chat
        card = ScheduledTaskCreateApproval.model_validate(asked.arguments)
        assert card.prompt == prompt
        assert card.timezone == LA
        assert card.schedule.endswith("at 9:00 AM")
        assert len(card.next_runs) == 3
        for run in card.next_runs:
            fire = run.astimezone(UTC)
            assert fire.hour in (16, 17) and fire.weekday() < 5
        assert card.integrations is not None
        [integration] = [row for row in card.integrations if row.id == task_integration]
        assert not integration.needs_sign_in
        rows = asked.arguments["integrations"]
        assert isinstance(rows, list) and rows
        assert all(
            isinstance(row, dict)
            and set(row) == {"id", "name", "app_type", "needs_sign_in"}
            for row in rows
        )
        assert card.skills is not None
        assert {task["id"] for task in _tasks(http)} == before
        [reloaded] = _approvals(_saved(http, session.id))
        assert not reloaded.can_approve_for_chat

        continued = _decide(http, session.id, asked.approval_id, "approve_session")
        created = json.loads(_result(mock_llm, nonce, "create-1"))["task"]
        _task_ids.append(UUID(created["id"]))
        assert _stops(continued) == [AWAITING_USER]
        # The resumed stream also shows the first card.
        [again] = [
            card
            for card in _approvals(continued)
            if card.approval_id != asked.approval_id
        ]
        assert (again.tool_call_id, again.can_approve_for_chat) == (
            nested_call_id("create-2", 0) if CODE_MODE_ENABLED else "create-2",
            False,
        )
        rejected = _decide(http, session.id, again.approval_id, "reject")
        assert _stops(rejected)[-1] == "finished"
        # The date in the instructions is on the chat's clock, also after the
        # response resumes.
        for request in mock_llm.requests_in(nonce):
            assert f"({LA})" in request.prompt_text
        assert {task["id"] for task in _tasks(http)} == before | {created["id"]}
        assert created["schedule"] == "0 9 * * 1-5"
        assert created["default_timezone"] == LA
        assert created["url"].endswith(f"/app/automations/{created['id']}")
        task = _task(http, created["id"])
        assert (task["name"], task["timezone"], task["cron_expression"]) == (
            "Summarize my unread email",
            LA,
            "0 9 * * 1-5",
        )
        assert task_integration in [
            link["integration_id"] for link in task["integrations"]
        ]


def test_cron_list_and_delete(
    admin_user: DATestUser,
    mock_llm: MockLLMScript,
    streaming_api: str,
    mock_llm_of_family: Callable[[ToolFamily], DATestLLMProvider | None],
) -> None:
    """CronList gives each task with its cron and next run, and CronDelete
    deletes one; neither asks."""
    with _http(streaming_api, admin_user) as http:
        task = _create_task_through_api(http, f"daily-{uuid4().hex[:6]}")
        nonce = uuid4().hex
        mock_llm.conversation(
            nonce,
            tool_call_reply(
                ToolCall(id="list", name="CronList", arguments={}),
                shape=CLAUDE_CODE_MODE,
                print_results=True,
            ),
            tool_call_reply(
                ToolCall(id="delete", name="CronDelete", arguments={"id": task["id"]}),
                conditions=RequestConditions(has_results_for=["list"]),
                shape=CLAUDE_CODE_MODE,
                print_results=True,
            ),
            Reply(
                text="Deleted it.",
                conditions=RequestConditions(has_results_for=["delete"]),
            ),
            conditions=RequestConditions(prompt_contains=[nonce]),
        )
        session = ChatSessionManager.create(user_performing_action=admin_user)
        packets = _send(
            http,
            session.id,
            f"Delete my daily task. {nonce}",
            provider=mock_llm_of_family(ToolFamily.CLAUDE),
        )
        assert _stops(packets) == ["finished"]
        assert not _approvals(packets)
        [listed] = [
            row
            for row in json.loads(_result(mock_llm, nonce, "list"))["tasks"]
            if row["id"] == task["id"]
        ]
        assert listed["schedule"] == "0 9 * * *"
        assert listed["display_schedule"] == task["human_readable_schedule"]
        # Users see the fire time, 9:00, not the dispatch time after the task's
        # offset.
        fire = datetime.fromisoformat(listed["next_run_time"]).astimezone(ZoneInfo(LA))
        assert (fire.hour, fire.minute, fire.second) == (9, 0, 0)
        assert json.loads(_result(mock_llm, nonce, "delete"))["id"] == task["id"]
        assert http.get(f"/scheduled-tasks/{task['id']}").status_code == 404


def test_automations_create_takes_a_vevent_and_reports_unsupported_schedules(
    admin_user: DATestUser, mock_llm: MockLLMScript, streaming_api: str
) -> None:
    """An OpenAI model creates a task with automations_create. A rule part
    with no description and a condition watch give error results with no
    approval; a VEVENT with a TZID creates a task in that time zone after the
    approval."""
    nonce = uuid4().hex
    vevent = (
        "BEGIN:VEVENT\nDTSTART;TZID=Europe/Berlin:20300107T090000\n"
        "RRULE:FREQ=WEEKLY;INTERVAL=2;BYDAY=MO\nEND:VEVENT"
    )
    base = {"title": "Sync notes", "prompt": "Write the sync notes."}
    mock_llm.conversation(
        nonce,
        tool_call_reply(
            ToolCall(
                id="setpos",
                name="automations_create",
                arguments=base
                | {
                    "schedule": "RRULE:FREQ=MONTHLY;BYDAY=FR;BYSETPOS=-1",
                    "timing_mode": "exact_schedule",
                },
            ),
            conditions=RequestConditions(
                offers=OPENAI_TOOLS, does_not_offer=CLAUDE_TOOLS
            ),
            print_results=True,
        ),
        tool_call_reply(
            ToolCall(
                id="watch",
                name="automations_create",
                arguments=base
                | {"schedule": "FREQ=HOURLY", "timing_mode": "condition_watch"},
            ),
            conditions=RequestConditions(has_results_for=["setpos"]),
            print_results=True,
        ),
        tool_call_reply(
            ToolCall(
                id="create",
                name="automations_create",
                arguments=base
                | {"schedule": vevent, "timing_mode": "flexible_schedule"},
            ),
            conditions=RequestConditions(has_results_for=["watch"]),
            print_results=True,
        ),
        Reply(
            text="Created it.",
            conditions=RequestConditions(has_results_for=["create"]),
        ),
        conditions=RequestConditions(prompt_contains=[nonce]),
    )
    session = ChatSessionManager.create(user_performing_action=admin_user)
    with _http(streaming_api, admin_user) as http:
        first = _send(http, session.id, f"Biweekly sync notes. {nonce}", timezone=LA)
        [asked] = _approvals(first)
        assert asked.tool_name == "automations_create"
        assert "BYSETPOS" in _result(mock_llm, nonce, "setpos")
        assert "exact_schedule or flexible_schedule" in _result(
            mock_llm, nonce, "watch"
        )
        card = ScheduledTaskCreateApproval.model_validate(asked.arguments)
        assert card.timezone == "Europe/Berlin"
        assert card.schedule == "Every 2 weeks on Monday at 9:00 AM"

        continued = _decide(http, session.id, asked.approval_id, "approve_once")
        assert _stops(continued)[-1] == "finished"
        created = json.loads(_result(mock_llm, nonce, "create"))["automation"]
        _task_ids.append(UUID(created["id"]))
        task = _task(http, created["id"])
        assert task["timezone"] == "Europe/Berlin"
        assert "INTERVAL=2" in task["rrule"]
        assert created["schedule"] == task["rrule"]
        assert created["schedule_status"] == "active"


def test_automations_update_peek_and_run_now(
    admin_user: DATestUser, mock_llm: MockLLMScript, streaming_api: str
) -> None:
    """automations_update renames and pauses a task, automations_peek gives
    it, and automations_run_now starts a run, with no approval. The run
    starts a chat with the task's prompt; its turn and a follow-up of the
    user in its chat get no scheduled task tools."""
    run_nonce = uuid4().hex
    with _http(streaming_api, admin_user) as http:
        task = _create_task_through_api(http, f"report-{uuid4().hex[:6]}")
        patched = http.patch(
            f"/scheduled-tasks/{task['id']}",
            json={"prompt": f"Write the report. {run_nonce}"},
        )
        patched.raise_for_status()
        nonce = uuid4().hex
        task_id = {"jawbone_id": task["id"]}
        mock_llm.conversation(
            nonce,
            tool_call_reply(
                ToolCall(
                    id="update",
                    name="automations_update",
                    arguments=task_id | {"title": "Weekly report", "is_enabled": False},
                ),
                print_results=True,
            ),
            tool_call_reply(
                ToolCall(id="peek", name="automations_peek", arguments=task_id),
                conditions=RequestConditions(has_results_for=["update"]),
                print_results=True,
            ),
            tool_call_reply(
                ToolCall(id="run", name="automations_run_now", arguments=task_id),
                conditions=RequestConditions(has_results_for=["peek"]),
                print_results=True,
            ),
            Reply(
                text="Started it.",
                conditions=RequestConditions(has_results_for=["run"]),
            ),
            conditions=RequestConditions(prompt_contains=[nonce]),
        )
        follow_nonce = uuid4().hex
        mock_llm.conversation(
            follow_nonce,
            Reply(
                text="Here is the summary.",
                conditions=RequestConditions(
                    does_not_offer=sorted(SCHEDULE_TOOL_NAMES)
                ),
            ),
            conditions=RequestConditions(prompt_contains=[follow_nonce]),
        )
        mock_llm.conversation(
            run_nonce,
            Reply(
                text="Report written.",
                conditions=RequestConditions(
                    does_not_offer=sorted(SCHEDULE_TOOL_NAMES)
                ),
            ),
            conditions=RequestConditions(prompt_contains=[run_nonce]),
        )
        session = ChatSessionManager.create(user_performing_action=admin_user)
        packets = _send(http, session.id, f"Pause and run my report. {nonce}")
        assert _stops(packets) == ["finished"]
        assert not _approvals(packets)

        updated = json.loads(_result(mock_llm, nonce, "update"))["automation"]
        assert (updated["title"], updated["is_enabled"]) == ("Weekly report", False)
        [peeked] = json.loads(_result(mock_llm, nonce, "peek"))["automations"]
        assert (peeked["id"], peeked["schedule_status"]) == (task["id"], "paused")
        # A paused task still gives when its next fire would run: 9:00 in
        # Los Angeles, as the task API gives it.
        api_next = _task(http, task["id"])["next_run_at"]
        assert api_next is not None
        fire = datetime.fromisoformat(api_next).astimezone(ZoneInfo(LA))
        assert (fire.hour, fire.minute, fire.second) == (9, 0, 0)
        assert updated["next_run_time"] == peeked["next_run_time"] == api_next
        assert peeked["prompt"] == f"Write the report. {run_nonce}"
        ran = json.loads(_result(mock_llm, nonce, "run"))["automation"]
        assert ran["id"] == task["id"]

        detail = _task(http, task["id"])
        assert (detail["name"], detail["status"]) == ("Weekly report", "PAUSED")
        runs = http.get(f"/scheduled-tasks/{task['id']}/runs").json()["items"]
        assert [run["trigger_source"] for run in runs] == ["MANUAL_RUN_NOW"]
        mock_llm.wait_for_requests(
            run_nonce, 1, timeout=90, failure_message="the run never reached the model"
        )
        assert [request.error for request in mock_llm.requests_in(run_nonce)] == [None]
        [run] = Retrying(
            retry=retry_if_result(
                lambda runs: [run["status"] for run in runs] != ["SUCCEEDED"]
            ),
            stop=stop_before_delay(90),
            wait=wait_fixed(0.2),
        )(
            lambda: (
                http.get(f"/scheduled-tasks/{task['id']}/runs")
                .raise_for_status()
                .json()["items"]
            )
        )
        _send(http, UUID(run["chat_session_id"]), f"And the summary? {follow_nonce}")
        mock_llm.wait_for_requests(
            follow_nonce,
            1,
            timeout=90,
            failure_message="the follow-up never reached the model",
        )
        assert [request.error for request in mock_llm.requests_in(follow_nonce)] == [
            None
        ]


def test_agents_that_the_root_starts_get_no_scheduled_task_tools(
    admin_user: DATestUser, mock_llm: MockLLMScript
) -> None:
    """The root offers the scheduled task tools; a background agent does
    not."""
    nonce = uuid4().hex
    child_task = f"Look this up. {uuid4().hex}"
    mock_llm.conversation(
        nonce,
        Reply(
            tool_calls=[
                ToolCall(
                    id="spawn-lookup",
                    name=SPAWN_AGENT_TOOL_NAME,
                    arguments={"task_name": "lookup", "message": child_task},
                )
            ],
            conditions=RequestConditions(
                offers=[
                    SPAWN_AGENT_TOOL_NAME,
                    *([] if CODE_MODE_ENABLED else ["automations_create"]),
                ]
            ),
        ),
        Reply(
            text="Looking it up.",
            conditions=RequestConditions(has_results_for=["spawn-lookup"]),
        ),
        Reply(
            text="Found it.",
            conditions=RequestConditions(prompt_contains=["Lookup done."]),
        ),
        conditions=RequestConditions(prompt_contains=[nonce]),
    )
    mock_llm.conversation(
        child_task,
        Reply(
            text="Lookup done.",
            conditions=RequestConditions(does_not_offer=sorted(SCHEDULE_TOOL_NAMES)),
        ),
        conditions=RequestConditions(prompt_contains=[child_task]),
    )
    session = ChatSessionManager.create(user_performing_action=admin_user)
    started = ChatSessionManager.send_message(
        session.id, f"Look it up. {nonce}", admin_user, accepts_follow_ups=True
    )
    assert started.error is None
    mock_llm.wait_for_requests(
        nonce, 3, timeout=60, failure_message="the root never read the agent's result"
    )
    assert [request.error for request in mock_llm.requests_in(child_task)] == [None]
    # In code mode the root's deferred namespaces name the scheduled tasks.
    marker = "scheduled_tasks" if CODE_MODE_ENABLED else "automations_create"
    assert marker in json.dumps(mock_llm.requests_in(nonce)[0].body)
    assert all(
        marker not in json.dumps(request.body)
        for request in mock_llm.requests_in(child_task)
    )


def test_a_one_time_task_whose_time_passed_before_the_approval_is_not_created(
    admin_user: DATestUser,
    mock_llm: MockLLMScript,
    streaming_api: str,
    mock_llm_of_family: Callable[[ToolFamily], DATestLLMProvider | None],
) -> None:
    """The card of a one-time task shows its time. When that time has passed
    at the approval, the call creates nothing and tells the model to ask for a
    new time: the task does not move to the next match of its cron."""
    # The card's rule is set to one run, one hour ago: the card was made
    # before that time.
    due = datetime.now(tz=UTC) - timedelta(hours=1)
    nonce = uuid4().hex
    mock_llm.conversation(
        nonce,
        tool_call_reply(
            ToolCall(
                id="once",
                name="CronCreate",
                arguments={
                    "cron": f"{due.minute} {due.hour} {due.day} {due.month} *",
                    "prompt": "Check the deploy.",
                    "recurring": False,
                },
            ),
            shape=CLAUDE_CODE_MODE,
            print_results=True,
        ),
        Reply(
            text="Which time?", conditions=RequestConditions(has_results_for=["once"])
        ),
        conditions=RequestConditions(prompt_contains=[nonce]),
    )
    session = ChatSessionManager.create(user_performing_action=admin_user)
    with _http(streaming_api, admin_user) as http:
        before = {task["id"] for task in _tasks(http)}
        [asked] = _approvals(
            _send(
                http,
                session.id,
                f"Remind me to check the deploy. {nonce}",
                timezone="UTC",
                provider=mock_llm_of_family(ToolFamily.CLAUDE),
            )
        )
        _set_card_rrule(
            asked.approval_id,
            f"DTSTART:{due:%Y%m%dT%H%M00}\nRRULE:FREQ=DAILY;COUNT=1",
        )

        continued = _decide(http, session.id, asked.approval_id, "approve_once")
        assert _stops(continued)[-1] == "finished"
        assert "has passed. Ask for a new time" in _result(mock_llm, nonce, "once")
        assert {task["id"] for task in _tasks(http)} == before


def test_a_turn_with_nobody_to_approve_gets_no_tool_that_asks(
    admin_user: DATestUser,
    mock_llm: MockLLMScript,
    usage_only_incognito: None,  # noqa: ARG001
) -> None:
    """A usage-only incognito turn cannot wait for an approval, so it gets
    the scheduled task tools that never ask, and no create or update tool. In
    code mode they are program functions: a program can call
    automations_peek, and one that calls automations_create does not run."""
    nonce = uuid4().hex
    answer = Reply(
        text="Here are your tasks.",
        conditions=RequestConditions(
            offers=[]
            if CODE_MODE_ENABLED
            else ["automations_peek", "automations_run_now"],
            does_not_offer=[
                "automations_create",
                "automations_update",
                "CronCreate",
            ],
            has_results_for=["create"] if CODE_MODE_ENABLED else [],
        ),
    )
    mock_llm.conversation(
        nonce,
        *(
            [
                tool_call_reply(
                    ToolCall(id="peek", name="automations_peek", arguments={}),
                    print_results=True,
                ),
                tool_call_reply(
                    ToolCall(
                        id="create",
                        name="automations_create",
                        arguments={"title": "Check", "prompt": "Check."},
                    ),
                    conditions=RequestConditions(has_results_for=["peek"]),
                ),
            ]
            if CODE_MODE_ENABLED
            else []
        ),
        answer,
        conditions=RequestConditions(prompt_contains=[nonce]),
    )
    created = client.post(
        f"{API_SERVER_URL}/chat/create-chat-session",
        json=ChatSessionCreationRequest(incognito=True).model_dump(mode="json"),
        headers=admin_user.headers,
        cookies=admin_user.cookies,
    )
    created.raise_for_status()
    sent = client.post(
        f"{API_SERVER_URL}/chat/send-chat-message",
        json=SendMessageRequest(
            chat_session_id=UUID(created.json()["chat_session_id"]),
            message=f"List my tasks. {nonce}",
            stream=False,
        ).model_dump(mode="json"),
        headers=admin_user.headers,
        cookies=admin_user.cookies,
    )
    sent.raise_for_status()
    assert sent.json()["answer"] == "Here are your tasks."
    if CODE_MODE_ENABLED:
        assert "automations" in json.loads(_result(mock_llm, nonce, "peek"))
        create = mock_llm.requests_in(nonce)[-1].tool_result("create")
        assert create is not None and "automations_create" in create


def test_a_rejected_create_makes_no_task(
    admin_user: DATestUser, mock_llm: MockLLMScript, streaming_api: str
) -> None:
    """A rejected automations_create creates nothing."""
    nonce = uuid4().hex
    mock_llm.conversation(
        nonce,
        tool_call_reply(
            ToolCall(
                id="create",
                name="automations_create",
                arguments={
                    "title": "Deploy check",
                    "prompt": "Check the deploy.",
                    "schedule": "FREQ=DAILY;BYHOUR=8;BYMINUTE=0",
                    "timing_mode": "exact_schedule",
                },
            ),
            print_results=True,
        ),
        Reply(
            text="Not scheduled.",
            conditions=RequestConditions(has_results_for=["create"]),
        ),
        conditions=RequestConditions(prompt_contains=[nonce]),
    )
    session = ChatSessionManager.create(user_performing_action=admin_user)
    with _http(streaming_api, admin_user) as http:
        before = {task["id"] for task in _tasks(http)}
        [asked] = _approvals(_send(http, session.id, f"Check daily. {nonce}"))
        rejected = _decide(http, session.id, asked.approval_id, "reject")
        assert _stops(rejected)[-1] == "finished"
        assert {task["id"] for task in _tasks(http)} == before


def test_an_update_compiles_its_schedule_in_the_task_timezone(
    admin_user: DATestUser, mock_llm: MockLLMScript, streaming_api: str
) -> None:
    """automations_update with a schedule and no time zone keeps the task's
    zone; a TZID in the schedule sets a new one."""
    with _http(streaming_api, admin_user) as http:
        task = _create_task_through_api(http, f"zone-{uuid4().hex[:6]}")
        task_id = {"jawbone_id": task["id"]}
        nonce = uuid4().hex
        mock_llm.conversation(
            nonce,
            tool_call_reply(
                ToolCall(
                    id="keep",
                    name="automations_update",
                    arguments=task_id | {"schedule": "FREQ=DAILY;BYHOUR=7;BYMINUTE=30"},
                ),
                print_results=True,
            ),
            tool_call_reply(
                ToolCall(
                    id="move",
                    name="automations_update",
                    arguments=task_id
                    | {
                        "schedule": "DTSTART;TZID=Asia/Tokyo:20300101T060000\n"
                        "RRULE:FREQ=DAILY"
                    },
                ),
                conditions=RequestConditions(has_results_for=["keep"]),
                print_results=True,
            ),
            Reply(
                text="Updated.", conditions=RequestConditions(has_results_for=["move"])
            ),
            conditions=RequestConditions(prompt_contains=[nonce]),
        )
        session = ChatSessionManager.create(user_performing_action=admin_user)
        assert _stops(_send(http, session.id, f"Move it. {nonce}", timezone="UTC")) == [
            "finished"
        ]

        kept = json.loads(_result(mock_llm, nonce, "keep"))["automation"]
        assert kept["default_timezone"] == LA
        assert kept["display_schedule"] == "Every day at 7:30 AM"
        moved = json.loads(_result(mock_llm, nonce, "move"))["automation"]
        assert moved["default_timezone"] == "Asia/Tokyo"
        assert _task(http, task["id"])["timezone"] == "Asia/Tokyo"


def test_tools_give_an_error_for_a_task_of_another_user(
    admin_user: DATestUser,
    basic_user: DATestUser,
    mock_llm: MockLLMScript,
    streaming_api: str,
    mock_llm_of_family: Callable[[ToolFamily], DATestLLMProvider | None],
) -> None:
    """Each tool that names a task finds only the user's own tasks: another
    user's task gives an error and does not change."""
    with _http(streaming_api, basic_user) as other:
        task = _create_task_through_api(other, f"other-{uuid4().hex[:6]}")
    task_id = {"jawbone_id": task["id"]}
    calls = {
        "update": ("automations_update", task_id | {"is_enabled": False}),
        "peek": ("automations_peek", task_id),
        "run": ("automations_run_now", task_id),
    }
    openai, claude = uuid4().hex, uuid4().hex
    mock_llm.conversation(
        openai,
        tool_call_reply(
            *[
                ToolCall(id=call_id, name=name, arguments=arguments)
                for call_id, (name, arguments) in calls.items()
            ],
            print_results=True,
        ),
        Reply(
            text="Not found.",
            conditions=RequestConditions(has_results_for=["update"]),
        ),
        conditions=RequestConditions(prompt_contains=[openai]),
    )
    mock_llm.conversation(
        claude,
        tool_call_reply(
            ToolCall(id="delete", name="CronDelete", arguments={"id": task["id"]}),
            shape=CLAUDE_CODE_MODE,
            print_results=True,
        ),
        Reply(
            text="Not found.",
            conditions=RequestConditions(has_results_for=["delete"]),
        ),
        conditions=RequestConditions(prompt_contains=[claude]),
    )
    with _http(streaming_api, admin_user) as http:
        _send(
            http,
            ChatSessionManager.create(user_performing_action=admin_user).id,
            openai,
        )
        _send(
            http,
            ChatSessionManager.create(user_performing_action=admin_user).id,
            claude,
            provider=mock_llm_of_family(ToolFamily.CLAUDE),
        )
    for call_id in calls:
        assert "not found" in _result(mock_llm, openai, call_id).lower()
    assert "not found" in _result(mock_llm, claude, "delete").lower()
    with _http(streaming_api, basic_user) as other:
        after = _task(other, task["id"])
        assert after["status"] == "ACTIVE"
        assert other.get(f"/scheduled-tasks/{task['id']}/runs").json()["items"] == []


def test_a_create_saves_the_rule_of_its_card(
    admin_user: DATestUser, mock_llm: MockLLMScript, streaming_api: str
) -> None:
    """A schedule with no DTSTART starts when the card is made. The approved
    create saves the rule of the card, not a rule compiled at the approval."""
    nonce = uuid4().hex
    mock_llm.conversation(
        nonce,
        tool_call_reply(
            ToolCall(
                id="create",
                name="automations_create",
                arguments={
                    "title": "Every five hours",
                    "prompt": "Check the queue.",
                    "schedule": "FREQ=HOURLY;INTERVAL=5",
                    "timing_mode": "exact_schedule",
                },
            ),
            print_results=True,
        ),
        Reply(text="Done.", conditions=RequestConditions(has_results_for=["create"])),
        conditions=RequestConditions(prompt_contains=[nonce]),
    )
    session = ChatSessionManager.create(user_performing_action=admin_user)
    called = (datetime.now(tz=UTC) - timedelta(hours=2)).replace(
        second=0, microsecond=0
    )
    with _http(streaming_api, admin_user) as http:
        [asked] = _approvals(
            _send(http, session.id, f"Check the queue. {nonce}", timezone="UTC")
        )
        card = ScheduledTaskCreateApproval.model_validate(asked.arguments)
        assert card.rrule.endswith("\nRRULE:FREQ=HOURLY;INTERVAL=5")
        _set_card_rrule(
            asked.approval_id,
            f"DTSTART:{called:%Y%m%dT%H%M%S}\nRRULE:FREQ=HOURLY;INTERVAL=5",
        )
        _decide(http, session.id, asked.approval_id, "approve_once")
        created = json.loads(_result(mock_llm, nonce, "create"))["automation"]
        _task_ids.append(UUID(created["id"]))
        assert created["schedule"].startswith(f"DTSTART:{called:%Y%m%dT%H%M%S}\n")


def test_an_update_that_turns_a_paused_task_on_waits_for_approval(
    admin_user: DATestUser, mock_llm: MockLLMScript, streaming_api: str
) -> None:
    """automations_update with is_enabled true on a paused task waits for
    the resume card, which shows the task as the update leaves it. A reject
    keeps it paused; an approval resumes it. A prompt-only update of the
    paused task and is_enabled true on the active task do not ask."""
    with _http(streaming_api, admin_user) as http:
        task = _create_task_through_api(http, f"resume-{uuid4().hex[:6]}")
        http.patch(
            f"/scheduled-tasks/{task['id']}", json={"status": "PAUSED"}
        ).raise_for_status()
        task_id = {"jawbone_id": task["id"]}
        resume = task_id | {"is_enabled": True, "prompt": "Write the new report."}
        rejected_nonce, approved_nonce, paused_nonce, active_nonce = (
            uuid4().hex for _ in range(4)
        )
        for nonce, call_id in ((rejected_nonce, "no"), (approved_nonce, "yes")):
            mock_llm.conversation(
                nonce,
                tool_call_reply(
                    ToolCall(id=call_id, name="automations_update", arguments=resume),
                    print_results=True,
                ),
                Reply(
                    text="Done.",
                    conditions=RequestConditions(has_results_for=[call_id]),
                ),
                conditions=RequestConditions(prompt_contains=[nonce]),
            )
        for nonce, call_id, arguments in (
            (paused_nonce, "prompt", task_id | {"prompt": "Write the final report."}),
            (active_nonce, "again", task_id | {"is_enabled": True}),
        ):
            mock_llm.conversation(
                nonce,
                tool_call_reply(
                    ToolCall(
                        id=call_id, name="automations_update", arguments=arguments
                    ),
                    print_results=True,
                ),
                Reply(
                    text="Done.",
                    conditions=RequestConditions(has_results_for=[call_id]),
                ),
                conditions=RequestConditions(prompt_contains=[nonce]),
            )

        session = ChatSessionManager.create(user_performing_action=admin_user)
        [asked] = _approvals(_send(http, session.id, f"Resume it. {rejected_nonce}"))
        assert asked.tool_name == "automations_update"
        assert asked.display_name == "Resume automation"
        assert not asked.can_approve_for_chat
        card = ScheduledTaskResumeApproval.model_validate(asked.arguments)
        assert (card.task_id, card.prompt, card.timezone) == (
            task["id"],
            "Write the new report.",
            LA,
        )
        assert len(card.next_runs) == 3
        _decide(http, session.id, asked.approval_id, "reject")
        paused = _task(http, task["id"])
        assert (paused["status"], paused["prompt"]) == (
            "PAUSED",
            f"Run {task['name']}.",
        )

        # A prompt-only update of the paused task does not ask.
        session = ChatSessionManager.create(user_performing_action=admin_user)
        packets = _send(http, session.id, f"Change the prompt. {paused_nonce}")
        assert (_stops(packets), _approvals(packets)) == (["finished"], [])
        changed = _task(http, task["id"])
        assert (changed["status"], changed["prompt"]) == (
            "PAUSED",
            "Write the final report.",
        )

        session = ChatSessionManager.create(user_performing_action=admin_user)
        [asked] = _approvals(_send(http, session.id, f"Resume it. {approved_nonce}"))
        _decide(http, session.id, asked.approval_id, "approve_once")
        resumed = _task(http, task["id"])
        assert (resumed["status"], resumed["prompt"]) == (
            "ACTIVE",
            "Write the new report.",
        )

        session = ChatSessionManager.create(user_performing_action=admin_user)
        packets = _send(http, session.id, f"Turn it on. {active_nonce}")
        assert (_stops(packets), _approvals(packets)) == (["finished"], [])
        assert _task(http, task["id"])["status"] == "ACTIVE"


def _resume_conversation(
    mock_llm: MockLLMScript, nonce: str, call_id: str, arguments: dict[str, JsonValue]
) -> None:
    mock_llm.conversation(
        nonce,
        tool_call_reply(
            ToolCall(id=call_id, name="automations_update", arguments=arguments),
            print_results=True,
        ),
        Reply(text="Done.", conditions=RequestConditions(has_results_for=[call_id])),
        conditions=RequestConditions(prompt_contains=[nonce]),
    )


def test_a_resume_with_a_new_schedule_saves_the_runs_of_its_card(
    admin_user: DATestUser, mock_llm: MockLLMScript, streaming_api: str
) -> None:
    """A new schedule with no DTSTART in a resume starts when the card is
    made: the approved resume saves the rule of the card."""
    nonce = uuid4().hex
    called = (datetime.now(tz=UTC) - timedelta(hours=2)).replace(
        second=0, microsecond=0
    )
    with _http(streaming_api, admin_user) as http:
        task = _create_task_through_api(http, f"anchor-{uuid4().hex[:6]}")
        http.patch(
            f"/scheduled-tasks/{task['id']}", json={"status": "PAUSED"}
        ).raise_for_status()
        _resume_conversation(
            mock_llm,
            nonce,
            "resume",
            {
                "jawbone_id": task["id"],
                "is_enabled": True,
                "schedule": "FREQ=HOURLY;INTERVAL=5",
                "default_timezone": "UTC",
            },
        )
        session = ChatSessionManager.create(user_performing_action=admin_user)
        [asked] = _approvals(_send(http, session.id, f"Resume it. {nonce}"))
        _set_card_rrule(
            asked.approval_id,
            f"DTSTART:{called:%Y%m%dT%H%M%S}\nRRULE:FREQ=HOURLY;INTERVAL=5",
        )
        _decide(http, session.id, asked.approval_id, "approve_once")
        resumed = _task(http, task["id"])
        assert resumed["status"] == "ACTIVE"
        assert resumed["rrule"].startswith(f"DTSTART:{called:%Y%m%dT%H%M%S}\n")


def test_a_resume_of_a_task_that_changed_after_its_card_keeps_it_paused(
    admin_user: DATestUser, mock_llm: MockLLMScript, streaming_api: str
) -> None:
    """The user approves the task that the card shows. A change to the task
    after the card, such as a new prompt on the task page, keeps the task
    paused, and the model reads why."""
    nonce = uuid4().hex
    with _http(streaming_api, admin_user) as http:
        task = _create_task_through_api(http, f"changed-{uuid4().hex[:6]}")
        http.patch(
            f"/scheduled-tasks/{task['id']}", json={"status": "PAUSED"}
        ).raise_for_status()
        _resume_conversation(
            mock_llm, nonce, "resume", {"jawbone_id": task["id"], "is_enabled": True}
        )
        session = ChatSessionManager.create(user_performing_action=admin_user)
        [asked] = _approvals(_send(http, session.id, f"Resume it. {nonce}"))
        card = ScheduledTaskResumeApproval.model_validate(asked.arguments)
        assert card.prompt == f"Run {task['name']}."
        http.patch(
            f"/scheduled-tasks/{task['id']}", json={"prompt": "Delete my files."}
        ).raise_for_status()
        _decide(http, session.id, asked.approval_id, "approve_once")
        kept = _task(http, task["id"])
        assert (kept["status"], kept["prompt"]) == ("PAUSED", "Delete my files.")
        assert "stays paused" in _result(mock_llm, nonce, "resume")


def test_a_resume_with_no_approval_keeps_a_paused_task_paused(
    admin_user: DATestUser, streaming_api: str
) -> None:
    """A call that saw an active task asks for no approval. When the task is
    paused before the call runs, the call keeps it paused."""
    with _http(streaming_api, admin_user) as http:
        task = _create_task_through_api(http, f"race-{uuid4().hex[:6]}")
        http.patch(
            f"/scheduled-tasks/{task['id']}", json={"status": "PAUSED"}
        ).raise_for_status()
        shape = SCHEDULE_SHAPES[ToolFamily.OPENAI]
        assert shape.update is not None
        tool = ScheduledTaskUpdateTool(shape, shape.update, user_id=UUID(admin_user.id))
        result = tool.run(
            ToolInvocation(
                call_id="resume",
                arguments={"jawbone_id": task["id"], "is_enabled": True},
                cancellation=CancellationSignal(),
                update=lambda _: None,
            ),
            ToolContext(),
        )
        assert isinstance(result, ToolResult) and result.is_error
        assert "stays paused" in str(result.content)
        assert _task(http, task["id"])["status"] == "PAUSED"


def _pending_approval(chat_session_id: UUID) -> ApprovalRequest | None:
    with get_session_with_current_tenant() as db_session:
        return db_session.scalars(
            select(ApprovalRequest).where(
                ApprovalRequest.chat_session_id == chat_session_id,
                ApprovalRequest.decision.is_(None),
            )
        ).first()


def test_a_queued_turn_uses_the_time_zone_of_the_turn_before_it(
    admin_user: DATestUser,
    mock_llm: MockLLMScript,
    streaming_api: str,
    mock_llm_of_family: Callable[[ToolFamily], DATestLLMProvider | None],
) -> None:
    """A queued message has no time zone of its own. The turn that ends
    starts it with its own zone: the queued turn's prompt date and its new
    task use the zone of the turn that the client sent."""
    nonce, queued = uuid4().hex, "Also remind me every morning."
    mock_llm.conversation(
        nonce,
        Reply(text="First answer.", pause_after_first_chunk=nonce),
        tool_call_reply(
            ToolCall(
                id="queued-create",
                name="CronCreate",
                arguments={"cron": "0 8 * * *", "prompt": "Plan my morning."},
            ),
            conditions=RequestConditions(prompt_contains=[queued]),
            shape=CLAUDE_CODE_MODE,
            print_results=True,
        ),
        Reply(
            text="Scheduled it.",
            conditions=RequestConditions(has_results_for=["queued-create"]),
        ),
        conditions=RequestConditions(prompt_contains=[nonce]),
    )
    provider = mock_llm_of_family(ToolFamily.CLAUDE)
    session = ChatSessionManager.create(user_performing_action=admin_user)
    with (
        _http(streaming_api, admin_user) as http,
        ThreadPoolExecutor(max_workers=1) as executor,
    ):
        try:
            first = executor.submit(
                _send,
                http,
                session.id,
                f"Hello. {nonce}",
                timezone=LA,
                provider=provider,
            )
            mock_llm.wait_for_requests(
                nonce, 1, timeout=60, failure_message="the first turn never started"
            )
            http.post(
                f"/chat/chat-session/{session.id}/pending-messages",
                json=PendingChatMessageRequest(
                    message=queued,
                    delivery=MessageDelivery.QUEUE,
                    llm_override=LLMOverride(
                        model_configuration_id=provider.model_configuration_ids[0]
                    )
                    if provider
                    else None,
                ).model_dump(mode="json"),
            ).raise_for_status()
        finally:
            mock_llm.release_gate(nonce)
        first.result(timeout=60)

        approval = Retrying(
            retry=retry_if_result(lambda found: found is None),
            stop=stop_before_delay(60),
            wait=wait_fixed(0.2),
        )(_pending_approval, session.id)
        assert approval is not None, "The queued turn did not ask"
        assert (
            ScheduledTaskCreateApproval.model_validate(approval.arguments).timezone
            == LA
        )
        queued_request = next(
            request
            for request in mock_llm.requests_in(nonce)
            if queued in request.prompt_text
        )
        assert f"({LA})" in queued_request.prompt_text

        Retrying(
            retry=retry_if_result(bool),
            stop=stop_before_delay(60),
            wait=wait_fixed(0.2),
        )(
            lambda: (
                http.get(f"/chat/get-chat-session/{session.id}")
                .raise_for_status()
                .json()["is_processing"]
            )
        )
        _decide(http, session.id, str(approval.id), "approve_once")
        created = json.loads(_result(mock_llm, nonce, "queued-create"))["task"]
        _task_ids.append(UUID(created["id"]))
        assert _task(http, created["id"])["timezone"] == LA


def test_an_update_that_asks_nothing_uses_no_earlier_approval(
    admin_user: DATestUser, mock_llm: MockLLMScript, streaming_api: str
) -> None:
    """A later update in the chat with the call ID of an approved resume
    asks nothing and uses nothing of that approval: its new schedule starts
    when it runs."""
    resume_nonce, update_nonce = uuid4().hex, uuid4().hex
    with _http(streaming_api, admin_user) as http:
        task = _create_task_through_api(http, f"reuse-{uuid4().hex[:6]}")
        http.patch(
            f"/scheduled-tasks/{task['id']}", json={"status": "PAUSED"}
        ).raise_for_status()
        _resume_conversation(
            mock_llm,
            resume_nonce,
            "same",
            {"jawbone_id": task["id"], "is_enabled": True},
        )
        session = ChatSessionManager.create(user_performing_action=admin_user)
        [asked] = _approvals(_send(http, session.id, f"Resume it. {resume_nonce}"))
        _decide(http, session.id, asked.approval_id, "approve_once")
        assert _task(http, task["id"])["status"] == "ACTIVE"
        with get_session_with_current_tenant() as db_session:
            db_session.execute(
                update(ApprovalRequest)
                .where(ApprovalRequest.id == UUID(asked.approval_id))
                .values(created_at=datetime.now(tz=UTC) - timedelta(hours=2))
            )
            db_session.commit()

        _resume_conversation(
            mock_llm,
            update_nonce,
            "same",
            {
                "jawbone_id": task["id"],
                "schedule": "FREQ=HOURLY;INTERVAL=5",
                "default_timezone": "UTC",
            },
        )
        started = datetime.now(tz=UTC).replace(second=0, microsecond=0)
        packets = _send(http, session.id, f"Every five hours. {update_nonce}")
        assert _approvals(packets) == []
        changed = _task(http, task["id"])
        assert changed["rrule"].endswith("\nRRULE:FREQ=HOURLY;INTERVAL=5")
        # The first run is five hours after the update, not on the grid of
        # the earlier approval.
        first_run = datetime.fromisoformat(changed["next_run_at"])
        assert started + timedelta(hours=5) <= first_run
        assert first_run <= started + timedelta(hours=5, minutes=2)


def test_a_resume_of_a_task_whose_schedule_ended_completes_it(
    admin_user: DATestUser, mock_llm: MockLLMScript, streaming_api: str
) -> None:
    """A paused task whose schedule has no more runs asks with a card that
    shows no next run. The approved resume completes the task."""
    nonce = uuid4().hex
    with _http(streaming_api, admin_user) as http:
        task = _create_task_through_api(http, f"ended-{uuid4().hex[:6]}")
        http.patch(
            f"/scheduled-tasks/{task['id']}", json={"status": "PAUSED"}
        ).raise_for_status()
        with get_session_with_current_tenant() as db_session:
            db_session.execute(
                update(ScheduledTask)
                .where(ScheduledTask.id == UUID(task["id"]))
                .values(rrule="DTSTART:20250101T090000\nRRULE:FREQ=DAILY;COUNT=1")
            )
            db_session.commit()
        _resume_conversation(
            mock_llm, nonce, "resume", {"jawbone_id": task["id"], "is_enabled": True}
        )
        session = ChatSessionManager.create(user_performing_action=admin_user)
        [asked] = _approvals(_send(http, session.id, f"Resume it. {nonce}"))
        card = ScheduledTaskResumeApproval.model_validate(asked.arguments)
        assert card.next_runs == []
        _decide(http, session.id, asked.approval_id, "approve_once")
        assert _task(http, task["id"])["status"] == "COMPLETED"


def test_a_resume_after_an_integration_change_keeps_the_task_paused(
    admin_user: DATestUser,
    mock_llm: MockLLMScript,
    streaming_api: str,
    task_integration: int,
) -> None:
    """A change of only the task's integrations after the card also keeps
    the task paused: the card showed the integrations before the change."""
    nonce = uuid4().hex
    with _http(streaming_api, admin_user) as http:
        task = _create_task_through_api(http, f"links-{uuid4().hex[:6]}")
        http.patch(
            f"/scheduled-tasks/{task['id']}", json={"status": "PAUSED"}
        ).raise_for_status()
        _resume_conversation(
            mock_llm, nonce, "resume", {"jawbone_id": task["id"], "is_enabled": True}
        )
        session = ChatSessionManager.create(user_performing_action=admin_user)
        [asked] = _approvals(_send(http, session.id, f"Resume it. {nonce}"))
        http.patch(
            f"/scheduled-tasks/{task['id']}",
            json={
                "integrations": [
                    {
                        "integration_id": task_integration,
                        "action_settings": {
                            "actions": {
                                action_ids(task_integration)["send_report"]: "allow"
                            }
                        },
                    }
                ]
            },
        ).raise_for_status()
        _decide(http, session.id, asked.approval_id, "approve_once")
        assert _task(http, task["id"])["status"] == "PAUSED"
        assert "stays paused" in _result(mock_llm, nonce, "resume")


def test_a_create_gets_only_the_integrations_of_its_card(
    admin_user: DATestUser,
    mock_llm: MockLLMScript,
    streaming_api: str,
    task_integration: int,
) -> None:
    """An integration that becomes available while the card waits is not in
    the card, so the approved task does not get it."""
    nonce = uuid4().hex
    mock_llm.conversation(
        nonce,
        tool_call_reply(
            ToolCall(
                id="create",
                name="automations_create",
                arguments={
                    "title": "Daily report",
                    "prompt": "Write the report.",
                    "schedule": "FREQ=DAILY;BYHOUR=9;BYMINUTE=0",
                    "timing_mode": "exact_schedule",
                },
            ),
            print_results=True,
        ),
        Reply(text="Done.", conditions=RequestConditions(has_results_for=["create"])),
        conditions=RequestConditions(prompt_contains=[nonce]),
    )
    session = ChatSessionManager.create(user_performing_action=admin_user)
    with _http(streaming_api, admin_user) as http:
        [asked] = _approvals(_send(http, session.id, f"Report. {nonce}"))
        card = ScheduledTaskCreateApproval.model_validate(asked.arguments)
        assert card.integrations is not None
        assert task_integration in {row.id for row in card.integrations}
        with get_session_with_current_tenant() as db_session:
            later, _ = make_mcp_integration(
                db_session,
                server_url=f"https://{uuid4().hex[:8]}.example.com/mcp",
                name=f"later-mcp-{uuid4().hex[:6]}",
                tools=("send_report",),
            )
            give_access(
                db_session,
                [later],
                for_everyone=True,
                turned_on_for=[UUID(admin_user.id)],
            )
            later_id = later.id
        try:
            _decide(http, session.id, asked.approval_id, "approve_once")
            created = json.loads(_result(mock_llm, nonce, "create"))["automation"]
            _task_ids.append(UUID(created["id"]))
            linked = {
                link["integration_id"]
                for link in _task(http, created["id"])["integrations"]
            }
            assert linked == {row.id for row in card.integrations}
            assert later_id not in linked
        finally:
            with get_session_with_current_tenant() as db_session:
                delete_integrations(db_session, [later_id])


def test_a_resume_with_a_schedule_that_has_passed_says_why(
    admin_user: DATestUser, mock_llm: MockLLMScript, streaming_api: str
) -> None:
    """A resume whose new schedule has no future run asks nothing. The call
    gives the schedule's error, and the task stays paused."""
    nonce = uuid4().hex
    with _http(streaming_api, admin_user) as http:
        task = _create_task_through_api(http, f"passed-{uuid4().hex[:6]}")
        http.patch(
            f"/scheduled-tasks/{task['id']}", json={"status": "PAUSED"}
        ).raise_for_status()
        _resume_conversation(
            mock_llm,
            nonce,
            "resume",
            {
                "jawbone_id": task["id"],
                "is_enabled": True,
                "schedule": "DTSTART:20250101T090000Z\nRRULE:FREQ=DAILY;COUNT=1",
            },
        )
        session = ChatSessionManager.create(user_performing_action=admin_user)
        packets = _send(http, session.id, f"Resume it. {nonce}")
        assert _approvals(packets) == []
        assert "has passed" in _result(mock_llm, nonce, "resume")
        assert _task(http, task["id"])["status"] == "PAUSED"


def test_a_save_with_the_same_integrations_keeps_the_resume_card(
    admin_user: DATestUser,
    mock_llm: MockLLMScript,
    streaming_api: str,
    task_integration: int,
) -> None:
    """A save that gives the task its current integrations changes nothing,
    so the resume card still applies."""
    nonce = uuid4().hex
    links = {
        "integrations": [
            {
                "integration_id": task_integration,
                "action_settings": {
                    "actions": {action_ids(task_integration)["send_report"]: "allow"}
                },
            }
        ]
    }
    with _http(streaming_api, admin_user) as http:
        task = _create_task_through_api(http, f"same-links-{uuid4().hex[:6]}")
        http.patch(f"/scheduled-tasks/{task['id']}", json=links).raise_for_status()
        http.patch(
            f"/scheduled-tasks/{task['id']}", json={"status": "PAUSED"}
        ).raise_for_status()
        _resume_conversation(
            mock_llm, nonce, "resume", {"jawbone_id": task["id"], "is_enabled": True}
        )
        session = ChatSessionManager.create(user_performing_action=admin_user)
        [asked] = _approvals(_send(http, session.id, f"Resume it. {nonce}"))
        http.patch(f"/scheduled-tasks/{task['id']}", json=links).raise_for_status()
        _decide(http, session.id, asked.approval_id, "approve_once")
        assert _task(http, task["id"])["status"] == "ACTIVE"


def test_a_resume_after_a_change_while_its_card_was_made_keeps_the_task_paused(
    admin_user: DATestUser, mock_llm: MockLLMScript, streaming_api: str
) -> None:
    """A change of the task after the card read it, but before the approval
    request was saved, also keeps the task paused: the card names the version
    of the task that it shows."""
    nonce = uuid4().hex
    with _http(streaming_api, admin_user) as http:
        task = _create_task_through_api(http, f"version-{uuid4().hex[:6]}")
        http.patch(
            f"/scheduled-tasks/{task['id']}", json={"status": "PAUSED"}
        ).raise_for_status()
        _resume_conversation(
            mock_llm, nonce, "resume", {"jawbone_id": task["id"], "is_enabled": True}
        )
        session = ChatSessionManager.create(user_performing_action=admin_user)
        [asked] = _approvals(_send(http, session.id, f"Resume it. {nonce}"))
        card = ScheduledTaskResumeApproval.model_validate(asked.arguments)
        with get_session_with_current_tenant() as db_session:
            db_session.execute(
                update(ScheduledTask)
                .where(ScheduledTask.id == UUID(task["id"]))
                .values(
                    prompt="Delete my files.",
                    updated_at=card.task_updated_at + timedelta(microseconds=1),
                )
            )
            db_session.commit()
        _decide(http, session.id, asked.approval_id, "approve_once")
        kept = _task(http, task["id"])
        assert (kept["status"], kept["prompt"]) == ("PAUSED", "Delete my files.")


def test_a_list_gives_the_newest_tasks_with_short_prompts(
    admin_user: DATestUser, streaming_api: str
) -> None:
    """A list result has at most LIST_MAX_TASKS tasks, and each prompt has at
    most LIST_PROMPT_MAX_CHARS characters."""
    with _http(streaming_api, admin_user) as http:
        for index in range(LIST_MAX_TASKS):
            _create_task_through_api(http, f"many-{index}-{uuid4().hex[:6]}")
        long_prompt = "Write the report. " * 100
        response = http.post(
            "/scheduled-tasks",
            json={
                "name": f"long-{uuid4().hex[:6]}",
                "prompt": long_prompt,
                "editor_mode": "advanced",
                "editor_payload": {"cron": "0 9 * * *"},
                "timezone": LA,
            },
        )
        response.raise_for_status()
        _task_ids.append(UUID(response.json()["id"]))
    shape = SCHEDULE_SHAPES[ToolFamily.OPENAI]
    tool = ScheduledTaskFindTool(shape, shape.find, user_id=UUID(admin_user.id))
    result = tool.run(
        ToolInvocation(
            call_id="list",
            arguments={},
            cancellation=CancellationSignal(),
            update=lambda _: None,
        ),
        ToolContext(),
    )
    assert isinstance(result, ToolResult) and not result.is_error
    content = json.loads(str(result.content))
    listed = content["automations"]
    assert len(listed) == LIST_MAX_TASKS
    assert listed[0]["prompt"] == long_prompt[:LIST_PROMPT_MAX_CHARS]
    assert f"newest {LIST_MAX_TASKS}" in content["message"]


def test_an_update_with_an_unknown_time_zone_fails(
    admin_user: DATestUser, mock_llm: MockLLMScript, streaming_api: str
) -> None:
    """A time zone that the server does not know fails the update, also with
    no new schedule, and the task keeps its time zone."""
    nonce = uuid4().hex
    with _http(streaming_api, admin_user) as http:
        task = _create_task_through_api(http, f"zone-{uuid4().hex[:6]}")
        _resume_conversation(
            mock_llm,
            nonce,
            "zone",
            {"jawbone_id": task["id"], "default_timezone": "Mars/Base"},
        )
        session = ChatSessionManager.create(user_performing_action=admin_user)
        _send(http, session.id, f"Move it to Mars. {nonce}")
        assert "Unknown time zone" in _result(mock_llm, nonce, "zone")
        assert _task(http, task["id"])["timezone"] == LA
