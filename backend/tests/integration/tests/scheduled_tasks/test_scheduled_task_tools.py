"""The chat agent manages scheduled tasks through the real chat API, with the
mock LLM calling the tools of each model family: a new task waits for the
user's approval, which the user gives for each task, and the task gets the
chat's time zone and each available integration."""

import json
from collections.abc import Callable, Generator, Iterator
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import httpx
import pytest
from sqlalchemy import delete, update
from tenacity import Retrying, retry_if_result, stop_before_delay, wait_fixed

from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.models import ApprovalRequest, ScheduledTask
from onyx.llm.model_capabilities import ToolFamily
from onyx.llm.override_models import LLMOverride
from onyx.scheduled_tasks.models import (
    ScheduledTaskCreateApproval,
    ScheduledTaskResumeApproval,
)
from onyx.server.query_and_chat.models import (
    ChatSessionCreationRequest,
    CurrentStreamInfo,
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
from onyx.tools.tool_implementations.scheduled_tasks.shapes import (
    SCHEDULE_TOOL_NAMES,
)
from tests.integration.common_utils.constants import API_SERVER_URL
from tests.integration.common_utils.http_client import client
from tests.integration.common_utils.managers.chat import ChatSessionManager
from tests.integration.common_utils.managers.mock_llm import MockLLMScript
from tests.integration.common_utils.test_models import DATestLLMProvider, DATestUser
from tests.integration.mock_services.mock_llm_server.models import (
    Reply,
    RequestConditions,
    ToolCall,
)

LA = "America/Los_Angeles"
CLAUDE_TOOLS = ["CronCreate", "CronList", "CronDelete"]
OPENAI_TOOLS = [
    "automations_create",
    "automations_update",
    "automations_peek",
    "automations_run_now",
]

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


def _http(streaming_api: str, user: DATestUser) -> httpx.Client:
    return httpx.Client(
        base_url=streaming_api, headers=user.headers, cookies=user.cookies, timeout=60
    )


def _packets(response: httpx.Response) -> Iterator[PacketObj]:
    response.raise_for_status()
    for line in response.iter_lines():
        data = json.loads(line) if line else {}
        if "obj" in data:
            yield Packet.model_validate(data).obj


def _send(
    http: httpx.Client,
    chat_session_id: UUID,
    message: str,
    *,
    timezone: str | None = None,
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
    http: httpx.Client, chat_session_id: UUID, approval_id: str, decision: str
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


def _saved(http: httpx.Client, chat_session_id: UUID) -> list[PacketObj]:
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
    result = mock_llm.requests_in(nonce)[-1].tool_result(call_id)
    assert result is not None
    return result


def _tasks(http: httpx.Client) -> list[dict[str, Any]]:
    response = http.get("/scheduled-tasks")
    response.raise_for_status()
    return response.json()["items"]


def _task(http: httpx.Client, task_id: str) -> dict[str, Any]:
    response = http.get(f"/scheduled-tasks/{task_id}")
    response.raise_for_status()
    return response.json()


def _create_task_through_api(http: httpx.Client, name: str) -> dict[str, Any]:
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
        Reply(
            tool_calls=[
                ToolCall(
                    id="create-1",
                    name="CronCreate",
                    arguments={"cron": "0 9 * * 1-5", "prompt": prompt},
                )
            ],
            conditions=RequestConditions(
                offers=CLAUDE_TOOLS, does_not_offer=OPENAI_TOOLS
            ),
        ),
        # The resumed response asks for a second task: its restored root
        # gates the call too.
        Reply(
            tool_calls=[
                ToolCall(
                    id="create-2",
                    name="CronCreate",
                    arguments={"cron": "0 8 * * *", "prompt": "Check the deploy."},
                )
            ],
            conditions=RequestConditions(has_results_for=["create-1"]),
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
        assert asked.display_name == (
            "Create the scheduled task \u201cSummarize my unread email\u201d"
        )
        assert not asked.can_approve_for_chat
        card = ScheduledTaskCreateApproval.model_validate(asked.arguments)
        assert card.prompt == prompt
        assert card.timezone == LA
        assert card.schedule.endswith("at 9:00 AM")
        assert len(card.next_runs) == 3
        # 9:00 in Los Angeles: 16:00 or 17:00 UTC, on weekdays.
        for run in card.next_runs:
            fire = run.astimezone(UTC)
            assert fire.hour in (16, 17) and fire.weekday() < 5
        assert card.integrations is not None
        [integration] = [row for row in card.integrations if row.id == task_integration]
        assert integration.allowed + integration.ask + integration.blocked == 1
        assert card.skills is not None
        # The task waits for the approval, and a reload offers no approval
        # for the chat either.
        assert {task["id"] for task in _tasks(http)} == before
        [reloaded] = _approvals(_saved(http, session.id))
        assert not reloaded.can_approve_for_chat

        continued = _decide(http, session.id, asked.approval_id, "approve_session")
        assert _stops(continued) == [AWAITING_USER]
        # The resumed stream also shows the first card.
        [again] = [
            card
            for card in _approvals(continued)
            if card.approval_id != asked.approval_id
        ]
        assert (again.tool_call_id, again.can_approve_for_chat) == ("create-2", False)
        rejected = _decide(http, session.id, again.approval_id, "reject")
        assert _stops(rejected)[-1] == "finished"
        # The date in the instructions is on the chat's clock, also after the
        # response resumes.
        for request in mock_llm.requests_in(nonce):
            assert f"({LA})" in request.prompt_text
        created = json.loads(_result(mock_llm, nonce, "create-1"))["task"]
        _task_ids.append(UUID(created["id"]))
        assert {task["id"] for task in _tasks(http)} == before | {created["id"]}
        assert created["schedule"] == "0 9 * * 1-5"
        assert created["default_timezone"] == LA
        assert created["url"].endswith(f"/app/scheduled-tasks/{created['id']}")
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
            Reply(tool_calls=[ToolCall(id="list", name="CronList", arguments={})]),
            Reply(
                tool_calls=[
                    ToolCall(
                        id="delete", name="CronDelete", arguments={"id": task["id"]}
                    )
                ],
                conditions=RequestConditions(has_results_for=["list"]),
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
        Reply(
            tool_calls=[
                ToolCall(
                    id="setpos",
                    name="automations_create",
                    arguments=base
                    | {
                        "schedule": "RRULE:FREQ=MONTHLY;BYDAY=FR;BYSETPOS=-1",
                        "timing_mode": "exact_schedule",
                    },
                )
            ],
            conditions=RequestConditions(
                offers=OPENAI_TOOLS, does_not_offer=CLAUDE_TOOLS
            ),
        ),
        Reply(
            tool_calls=[
                ToolCall(
                    id="watch",
                    name="automations_create",
                    arguments=base
                    | {"schedule": "FREQ=HOURLY", "timing_mode": "condition_watch"},
                )
            ],
            conditions=RequestConditions(has_results_for=["setpos"]),
        ),
        Reply(
            tool_calls=[
                ToolCall(
                    id="create",
                    name="automations_create",
                    arguments=base
                    | {"schedule": vevent, "timing_mode": "flexible_schedule"},
                )
            ],
            conditions=RequestConditions(has_results_for=["watch"]),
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
            Reply(
                tool_calls=[
                    ToolCall(
                        id="update",
                        name="automations_update",
                        arguments=task_id
                        | {"title": "Weekly report", "is_enabled": False},
                    )
                ]
            ),
            Reply(
                tool_calls=[
                    ToolCall(id="peek", name="automations_peek", arguments=task_id)
                ],
                conditions=RequestConditions(has_results_for=["update"]),
            ),
            Reply(
                tool_calls=[
                    ToolCall(id="run", name="automations_run_now", arguments=task_id)
                ],
                conditions=RequestConditions(has_results_for=["peek"]),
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
        # The run's chat reaches the model with no scheduled task tools.
        mock_llm.wait_for_requests(
            run_nonce, 1, timeout=90, failure_message="the run never reached the model"
        )
        assert [request.error for request in mock_llm.requests_in(run_nonce)] == [None]
        # A follow-up of the user in the run's chat, once the run ends, gets
        # none either.
        [run] = Retrying(
            retry=retry_if_result(
                lambda runs: [run["status"] for run in runs] != ["SUCCEEDED"]
            ),
            stop=stop_before_delay(90),
            wait=wait_fixed(0.2),
        )(lambda: http.get(f"/scheduled-tasks/{task['id']}/runs").json()["items"])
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
                offers=[SPAWN_AGENT_TOOL_NAME, "automations_create"]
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


def test_a_one_time_task_whose_time_passed_before_the_approval_is_not_created(
    admin_user: DATestUser,
    mock_llm: MockLLMScript,
    streaming_api: str,
    mock_llm_of_family: Callable[[ToolFamily], DATestLLMProvider | None],
) -> None:
    """The time of a one-time task is the first match after the model's call.
    When it has passed at the approval, the call creates nothing and tells
    the model to ask for a new time."""
    # The call was made a day ago, for a time one hour ago.
    due = datetime.now(tz=UTC) - timedelta(hours=1)
    nonce = uuid4().hex
    mock_llm.conversation(
        nonce,
        Reply(
            tool_calls=[
                ToolCall(
                    id="once",
                    name="CronCreate",
                    arguments={
                        "cron": f"{due.minute} {due.hour} {due.day} {due.month} *",
                        "prompt": "Check the deploy.",
                        "recurring": False,
                    },
                )
            ]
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
        with get_session_with_current_tenant() as db_session:
            db_session.execute(
                update(ApprovalRequest)
                .where(ApprovalRequest.id == UUID(asked.approval_id))
                .values(created_at=datetime.now(tz=UTC) - timedelta(days=1))
            )
            db_session.commit()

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
    the scheduled task tools that never ask, and no create or update tool."""
    nonce = uuid4().hex
    mock_llm.conversation(
        nonce,
        Reply(
            text="Here are your tasks.",
            conditions=RequestConditions(
                offers=["automations_peek", "automations_run_now"],
                does_not_offer=[
                    "automations_create",
                    "automations_update",
                    "CronCreate",
                ],
            ),
        ),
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


def test_a_rejected_create_makes_no_task(
    admin_user: DATestUser, mock_llm: MockLLMScript, streaming_api: str
) -> None:
    """A rejected automations_create creates nothing."""
    nonce = uuid4().hex
    mock_llm.conversation(
        nonce,
        Reply(
            tool_calls=[
                ToolCall(
                    id="create",
                    name="automations_create",
                    arguments={
                        "title": "Deploy check",
                        "prompt": "Check the deploy.",
                        "schedule": "FREQ=DAILY;BYHOUR=8;BYMINUTE=0",
                        "timing_mode": "exact_schedule",
                    },
                )
            ]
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
            Reply(
                tool_calls=[
                    ToolCall(
                        id="keep",
                        name="automations_update",
                        arguments=task_id
                        | {"schedule": "FREQ=DAILY;BYHOUR=7;BYMINUTE=30"},
                    )
                ]
            ),
            Reply(
                tool_calls=[
                    ToolCall(
                        id="move",
                        name="automations_update",
                        arguments=task_id
                        | {
                            "schedule": "DTSTART;TZID=Asia/Tokyo:20300101T060000\n"
                            "RRULE:FREQ=DAILY"
                        },
                    )
                ],
                conditions=RequestConditions(has_results_for=["keep"]),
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
        Reply(
            tool_calls=[
                ToolCall(id=call_id, name=name, arguments=arguments)
                for call_id, (name, arguments) in calls.items()
            ]
        ),
        Reply(
            text="Not found.",
            conditions=RequestConditions(has_results_for=list(calls)),
        ),
        conditions=RequestConditions(prompt_contains=[openai]),
    )
    mock_llm.conversation(
        claude,
        Reply(
            tool_calls=[
                ToolCall(id="delete", name="CronDelete", arguments={"id": task["id"]})
            ]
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


def test_a_schedule_with_no_start_starts_when_the_model_called(
    admin_user: DATestUser, mock_llm: MockLLMScript, streaming_api: str
) -> None:
    """A schedule with no DTSTART starts at the model's call, which the
    approval request records, not at the approval."""
    nonce = uuid4().hex
    mock_llm.conversation(
        nonce,
        Reply(
            tool_calls=[
                ToolCall(
                    id="create",
                    name="automations_create",
                    arguments={
                        "title": "Every five hours",
                        "prompt": "Check the queue.",
                        "schedule": "FREQ=HOURLY;INTERVAL=5",
                        "timing_mode": "exact_schedule",
                    },
                )
            ]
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
        with get_session_with_current_tenant() as db_session:
            db_session.execute(
                update(ApprovalRequest)
                .where(ApprovalRequest.id == UUID(asked.approval_id))
                .values(created_at=called)
            )
            db_session.commit()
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
                Reply(
                    tool_calls=[
                        ToolCall(
                            id=call_id, name="automations_update", arguments=resume
                        )
                    ]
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
                Reply(
                    tool_calls=[
                        ToolCall(
                            id=call_id, name="automations_update", arguments=arguments
                        )
                    ]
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
        assert asked.display_name == (
            f"Resume the scheduled task \u201c{task['name']}\u201d"
        )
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

        # is_enabled true on the active task does not ask.
        session = ChatSessionManager.create(user_performing_action=admin_user)
        packets = _send(http, session.id, f"Turn it on. {active_nonce}")
        assert (_stops(packets), _approvals(packets)) == (["finished"], [])
        assert _task(http, task["id"])["status"] == "ACTIVE"
