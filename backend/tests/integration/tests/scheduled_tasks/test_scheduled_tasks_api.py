"""Scheduled tasks tests (HTTP contract)."""

from __future__ import annotations

from collections.abc import Generator
from datetime import UTC, datetime, timedelta
from itertools import pairwise
from typing import Any
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import httpx2
import pytest
from sqlalchemy import delete, select

from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import (
    ScheduledTaskRunStatus,
    ScheduledTaskStatus,
    ScheduledTaskTriggerSource,
)
from onyx.db.models import ScheduledTask, ScheduledTaskRun
from onyx.db.scheduled_task import insert_run, mark_run_status
from tests.integration.common_utils.constants import API_SERVER_URL
from tests.integration.common_utils.http_client import client
from tests.integration.common_utils.integration_rows import action_ids
from tests.integration.common_utils.managers.mock_llm import MockLLMScript
from tests.integration.common_utils.managers.scheduled_task import (
    ScheduledTaskManager,
)
from tests.integration.common_utils.test_models import DATestUser
from tests.integration.mock_services.mock_llm_server.models import (
    Reply,
    RequestConditions,
)

_created_task_ids: list[UUID] = []


@pytest.fixture(autouse=True)
def _delete_created_tasks(_db_access: None) -> Generator[None, None, None]:  # noqa: ARG001
    try:
        yield
    finally:
        if _created_task_ids:
            with get_session_with_current_tenant() as db_session:
                db_session.execute(
                    delete(ScheduledTask).where(ScheduledTask.id.in_(_created_task_ids))
                )
                db_session.commit()
            _created_task_ids.clear()


def _url(*parts: str) -> str:
    base = f"{API_SERVER_URL}/scheduled-tasks"
    if not parts:
        return base
    return base + "/" + "/".join(parts)


def _create_task(
    user: DATestUser,
    *,
    name: str | None = None,
    prompt: str = "Run the daily check.",
    editor_mode: str = "interval",
    editor_payload: dict[str, Any] | None = None,
    status: ScheduledTaskStatus = ScheduledTaskStatus.ACTIVE,
    run_immediately: bool = False,
    integrations: list[dict[str, Any]] | None = None,
    timezone: str | None = None,
    mentions: list[dict[str, Any]] | None = None,
) -> httpx2.Response:
    body: dict[str, Any] = {
        "name": name or f"task-{uuid4().hex[:8]}",
        "prompt": prompt,
        "editor_mode": editor_mode,
        "editor_payload": editor_payload or {"unit": "hours", "every": 1},
        "status": status.value,
        "run_immediately": run_immediately,
    }
    if integrations is not None:
        body["integrations"] = integrations
    if timezone is not None:
        body["timezone"] = timezone
    if mentions is not None:
        body["mentions"] = mentions
    response = client.post(
        _url(),
        json=body,
        headers=user.headers,
        cookies=user.cookies,
    )
    if response.is_success:
        _created_task_ids.append(UUID(response.json()["id"]))
    return response


def _patch_task(
    user: DATestUser, task_id: UUID, body: dict[str, Any]
) -> httpx2.Response:
    return client.patch(
        _url(str(task_id)),
        json=body,
        headers=user.headers,
        cookies=user.cookies,
    )


def _delete_task(user: DATestUser, task_id: UUID) -> httpx2.Response:
    return client.delete(
        _url(str(task_id)),
        headers=user.headers,
        cookies=user.cookies,
    )


def _run_now(user: DATestUser, task_id: UUID) -> httpx2.Response:
    return client.post(
        _url(str(task_id), "run-now"),
        headers=user.headers,
        cookies=user.cookies,
    )


def _list_runs(
    user: DATestUser,
    task_id: UUID,
    *,
    cursor: str | None = None,
    limit: int | None = None,
    unviewed: bool = False,
) -> httpx2.Response:
    params: dict[str, Any] = {}
    if unviewed:
        params["unviewed"] = True
    if cursor is not None:
        params["cursor"] = cursor
    if limit is not None:
        params["limit"] = limit
    return client.get(
        _url(str(task_id), "runs"),
        params=params or None,
        headers=user.headers,
        cookies=user.cookies,
    )


def _get_task_row(task_id: UUID) -> ScheduledTask | None:
    with get_session_with_current_tenant() as db_session:
        return db_session.execute(
            select(ScheduledTask).where(ScheduledTask.id == task_id)
        ).scalar_one_or_none()


def _get_runs_for_task(task_id: UUID) -> list[ScheduledTaskRun]:
    with get_session_with_current_tenant() as db_session:
        return list(
            db_session.execute(
                select(ScheduledTaskRun)
                .where(ScheduledTaskRun.task_id == task_id)
                .order_by(ScheduledTaskRun.started_at.desc())
            )
            .scalars()
            .all()
        )


def test_a_schedule_runs_at_local_times_of_its_timezone(
    admin_user: DATestUser,
) -> None:
    response = _create_task(
        admin_user,
        editor_mode="daily_weekly",
        editor_payload={"time_of_day": "09:00", "weekdays": [1, 2, 3, 4, 5]},
        timezone="America/Los_Angeles",
    )
    response.raise_for_status()
    body = response.json()

    assert body["timezone"] == "America/Los_Angeles"
    assert body["cron_expression"] == "0 9 * * 1-5"
    assert body["editor_state"] == {
        "mode": "daily_weekly",
        "payload": {"time_of_day": "09:00", "weekdays": [1, 2, 3, 4, 5]},
    }
    assert body["rrule"].splitlines()[1] == (
        "RRULE:FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR;BYHOUR=9;BYMINUTE=0"
    )
    assert body["human_readable_schedule"] == (
        "Every week on Monday, Tuesday, Wednesday, Thursday and Friday at 9:00 AM"
    )
    local_runs = [
        datetime.fromisoformat(run).astimezone(ZoneInfo("America/Los_Angeles"))
        for run in body["next_runs"]
    ]
    assert len(local_runs) == 3
    assert all((run.hour, run.minute) == (9, 0) for run in local_runs)
    assert all(run.isoweekday() <= 5 for run in local_runs)
    assert datetime.fromisoformat(body["next_run_at"]) == datetime.fromisoformat(
        body["next_runs"][0]
    )
    listed = client.get(_url(), headers=admin_user.headers, cookies=admin_user.cookies)
    listed.raise_for_status()
    [item] = [i for i in listed.json()["items"] if i["id"] == body["id"]]
    assert datetime.fromisoformat(item["next_run_at"]) == datetime.fromisoformat(
        body["next_runs"][0]
    )
    row = _get_task_row(UUID(body["id"]))
    assert row is not None
    assert (row.rrule, row.timezone) == (body["rrule"], "America/Los_Angeles")


def test_a_request_without_a_timezone_uses_utc(admin_user: DATestUser) -> None:
    response = _create_task(admin_user)
    response.raise_for_status()

    assert response.json()["timezone"] == "UTC"
    assert _create_task(admin_user, timezone="Mars/Olympus_Mons").status_code == 422


def test_a_timezone_change_moves_the_next_run(admin_user: DATestUser) -> None:
    response = _create_task(
        admin_user,
        editor_mode="daily_weekly",
        editor_payload={"time_of_day": "09:00", "weekdays": []},
    )
    response.raise_for_status()
    before = response.json()

    patch = _patch_task(admin_user, UUID(before["id"]), {"timezone": "Asia/Tokyo"})
    patch.raise_for_status()
    after = patch.json()

    assert after["timezone"] == "Asia/Tokyo"
    assert after["rrule"] == before["rrule"]
    next_run = datetime.fromisoformat(after["next_runs"][0])
    assert next_run.astimezone(ZoneInfo("Asia/Tokyo")).hour == 9
    assert after["next_run_at"] != before["next_run_at"]


def test_an_interval_counts_from_the_save_time(admin_user: DATestUser) -> None:
    response = _create_task(
        admin_user,
        editor_mode="interval",
        editor_payload={"unit": "minutes", "every": 90},
    )
    response.raise_for_status()
    body = response.json()

    assert body["rrule"].splitlines()[1] == "RRULE:FREQ=MINUTELY;INTERVAL=90"
    assert body["cron_expression"] is None
    assert body["human_readable_schedule"] == "Every 90 minutes"
    runs = [datetime.fromisoformat(run) for run in body["next_runs"]]
    assert [b - a for a, b in pairwise(runs)] == [timedelta(minutes=90)] * 2
    # A save does not fire at once: the first dispatch follows the first fire.
    assert datetime.fromisoformat(body["next_run_at"]) >= runs[0]
    created = datetime.fromisoformat(body["created_at"])
    assert timedelta(0) < runs[0] - created <= timedelta(minutes=90)


def test_a_rename_keeps_the_schedule_and_its_timezone(
    admin_user: DATestUser,
) -> None:
    response = _create_task(
        admin_user,
        editor_mode="interval",
        editor_payload={"unit": "minutes", "every": 90},
        timezone="Asia/Tokyo",
    )
    response.raise_for_status()
    created = response.json()

    patch = _patch_task(admin_user, UUID(created["id"]), {"name": "Renamed"})
    patch.raise_for_status()

    assert (patch.json()["rrule"], patch.json()["timezone"]) == (
        created["rrule"],
        "Asia/Tokyo",
    )
    assert patch.json()["next_run_at"] == created["next_run_at"]


def test_a_resumed_task_whose_rule_ended_is_completed(admin_user: DATestUser) -> None:
    response = _create_task(admin_user, status=ScheduledTaskStatus.PAUSED)
    response.raise_for_status()
    task_id = UUID(response.json()["id"])
    with get_session_with_current_tenant() as db_session:
        task = db_session.get_one(ScheduledTask, task_id)
        task.rrule = "DTSTART:20260101T090000\nRRULE:FREQ=DAILY;UNTIL=20260103T090000"
        db_session.commit()

    resume = _patch_task(admin_user, task_id, {"status": "ACTIVE"})

    assert resume.status_code == 200
    assert resume.json()["status"] == "COMPLETED"
    assert resume.json()["next_run_at"] is None


def test_run_now_on_a_completed_task_keeps_it_completed(
    admin_user: DATestUser,
) -> None:
    response = _create_task(admin_user)
    response.raise_for_status()
    task_id = UUID(response.json()["id"])
    with get_session_with_current_tenant() as db_session:
        task = db_session.get_one(ScheduledTask, task_id)
        task.status = ScheduledTaskStatus.COMPLETED
        task.next_run_at = None
        db_session.commit()

    run = _run_now(admin_user, task_id)
    run.raise_for_status()

    assert run.json()["status"] == ScheduledTaskRunStatus.QUEUED.value
    row = _get_task_row(task_id)
    assert row is not None
    assert (row.status, row.next_run_at) == (ScheduledTaskStatus.COMPLETED, None)


def test_a_completed_task_stays_listed_and_cannot_be_resumed(
    admin_user: DATestUser,
) -> None:
    response = _create_task(admin_user)
    response.raise_for_status()
    task_id = UUID(response.json()["id"])
    with get_session_with_current_tenant() as db_session:
        task = db_session.get_one(ScheduledTask, task_id)
        task.status = ScheduledTaskStatus.COMPLETED
        task.next_run_at = None
        db_session.commit()

    listed = client.get(_url(), headers=admin_user.headers, cookies=admin_user.cookies)
    listed.raise_for_status()
    [item] = [i for i in listed.json()["items"] if i["id"] == str(task_id)]
    assert item["status"] == "COMPLETED"

    resume = _patch_task(admin_user, task_id, {"status": "ACTIVE"})
    assert resume.status_code == 400
    assert "completed" in resume.json()["detail"]
    assert _patch_task(admin_user, task_id, {"status": "COMPLETED"}).status_code == 422
    reschedule = _patch_task(
        admin_user,
        task_id,
        {
            "editor_mode": "daily_weekly",
            "editor_payload": {"time_of_day": "09:00", "weekdays": []},
        },
    )
    assert reschedule.status_code == 400
    renamed = _patch_task(admin_user, task_id, {"name": "Renamed"})
    renamed.raise_for_status()
    assert renamed.json()["status"] == "COMPLETED"
    assert renamed.json()["next_runs"] == []


def test_a_new_task_uses_each_available_integration(
    admin_user: DATestUser, task_integration: int
) -> None:
    catalog = client.get(
        _url("action-policies"),
        headers=admin_user.headers,
        cookies=admin_user.cookies,
    )
    catalog.raise_for_status()
    view = next(row for row in catalog.json() if row["id"] == task_integration)
    inherit = {"default": "inherit", "actions": {}, "argument_overrides": {}}
    assert view["enabled"] is True
    assert view["action_settings"] == inherit

    response = _create_task(admin_user)
    response.raise_for_status()
    assert sorted(
        response.json()["integrations"], key=lambda link: link["integration_id"]
    ) == sorted(
        (
            {"integration_id": row["id"], "action_settings": row["action_settings"]}
            for row in catalog.json()
            if row["action_settings"] is not None
        ),
        key=lambda link: link["integration_id"],
    )

    listed = _create_task(admin_user, integrations=[])
    listed.raise_for_status()
    assert listed.json()["integrations"] == []


def test_create_and_patch_task_integrations(
    admin_user: DATestUser, task_integration: int, send_report: int
) -> None:
    send_report = action_ids(task_integration)["send_report"]
    link = {
        "integration_id": task_integration,
        "action_settings": {
            "default": "inherit",
            "actions": {str(send_report): "allow"},
            "argument_overrides": {},
        },
    }
    response = _create_task(admin_user, integrations=[link])
    response.raise_for_status()
    task_id = UUID(response.json()["id"])
    assert response.json()["integrations"] == [link]

    response = client.get(
        _url(str(task_id), "action-policies"),
        headers=admin_user.headers,
        cookies=admin_user.cookies,
    )
    response.raise_for_status()
    view = next(row for row in response.json() if row["id"] == task_integration)
    assert view["enabled"] is True
    assert view["runnable"] is True
    assert view["action_settings"] == link["action_settings"]
    action = view["actions"][0]
    assert (action["id"], action["key"], action["available"]) == (
        send_report,
        "send_report",
        True,
    )
    assert action["integration_policy"] == "ask"
    assert action["locked"] is False

    response = _patch_task(admin_user, task_id, {"name": "Renamed"})
    response.raise_for_status()
    assert response.json()["integrations"] == [link]
    response = _patch_task(admin_user, task_id, {"integrations": []})
    response.raise_for_status()
    assert response.json()["integrations"] == []


def test_task_integrations_reject_unknown_integrations_and_actions(
    admin_user: DATestUser, task_integration: int
) -> None:
    unknown_action = {
        "integration_id": task_integration,
        "action_settings": {"actions": {"2000000000": "allow"}},
    }
    assert _create_task(admin_user, integrations=[unknown_action]).status_code == 400
    unknown_integration = {"integration_id": -1, "action_settings": {}}
    assert (
        _create_task(admin_user, integrations=[unknown_integration]).status_code == 404
    )


def test_create_task_interval_days_requires_time_of_day(admin_user: DATestUser) -> None:
    response = _create_task(
        admin_user,
        editor_mode="interval",
        editor_payload={"unit": "days", "every": 1},
    )
    assert response.status_code == 422


def test_create_with_run_immediately_enqueues(admin_user: DATestUser) -> None:
    response = _create_task(admin_user, run_immediately=True)
    response.raise_for_status()
    task_id = UUID(response.json()["id"])

    runs = _get_runs_for_task(task_id)
    assert len(runs) >= 1
    [run] = [
        r for r in runs if r.trigger_source == ScheduledTaskTriggerSource.MANUAL_RUN_NOW
    ]
    # Executor may have advanced the run past QUEUED already.
    assert run.status in {
        ScheduledTaskRunStatus.QUEUED,
        ScheduledTaskRunStatus.RUNNING,
        ScheduledTaskRunStatus.SUCCEEDED,
        ScheduledTaskRunStatus.FAILED,
        ScheduledTaskRunStatus.SKIPPED,
    }


def test_patch_task_recomputes_next_run_at_on_schedule_change(
    admin_user: DATestUser,
) -> None:
    response = _create_task(
        admin_user,
        editor_mode="interval",
        editor_payload={"unit": "hours", "every": 1},
    )
    response.raise_for_status()
    task_id = UUID(response.json()["id"])
    before = _get_task_row(task_id)
    assert before is not None
    before_next = before.next_run_at
    assert before_next is not None
    # Far from the hourly run, which any fixed time equals at one minute a day.
    new_time = (before_next + timedelta(hours=12)).astimezone(UTC)

    patch = _patch_task(
        admin_user,
        task_id,
        {
            "editor_mode": "interval",
            "editor_payload": {
                "unit": "days",
                "every": 1,
                "time_of_day": f"{new_time:%H:%M}",
            },
        },
    )
    patch.raise_for_status()
    after = _get_task_row(task_id)
    assert after is not None
    assert after.rrule != before.rrule
    if after.status == ScheduledTaskStatus.ACTIVE:
        assert after.next_run_at is not None
        assert after.next_run_at != before_next


def test_run_now_on_paused_task_allowed(admin_user: DATestUser) -> None:
    response = _create_task(admin_user, status=ScheduledTaskStatus.PAUSED)
    response.raise_for_status()
    task_id = UUID(response.json()["id"])

    response = _run_now(admin_user, task_id)
    response.raise_for_status()
    body = response.json()
    assert "run_id" in body
    assert body["status"] == ScheduledTaskRunStatus.QUEUED.value

    runs = _get_runs_for_task(task_id)
    assert any(
        r.trigger_source == ScheduledTaskTriggerSource.MANUAL_RUN_NOW for r in runs
    )


def test_run_now_is_refused_while_a_run_is_in_flight(admin_user: DATestUser) -> None:
    response = _create_task(admin_user, status=ScheduledTaskStatus.PAUSED)
    response.raise_for_status()
    task_id = UUID(response.json()["id"])
    with get_session_with_current_tenant() as db_session:
        insert_run(
            db_session=db_session,
            task_id=task_id,
            trigger_source=ScheduledTaskTriggerSource.SCHEDULED,
        )
        db_session.commit()

    response = _run_now(admin_user, task_id)

    assert response.status_code == 409
    assert len(_get_runs_for_task(task_id)) == 1


def test_a_prompt_over_the_limit_is_rejected(admin_user: DATestUser) -> None:
    response = _create_task(admin_user, prompt="x" * 20_001)

    assert response.status_code == 422


def test_a_task_saved_with_a_longer_prompt_can_still_be_edited(
    admin_user: DATestUser,
) -> None:
    response = _create_task(admin_user)
    response.raise_for_status()
    task_id = UUID(response.json()["id"])
    long_prompt = "x" * 20_001
    with get_session_with_current_tenant() as db_session:
        task = db_session.get(ScheduledTask, task_id)
        assert task is not None
        task.prompt = f" {long_prompt}\n"
        db_session.commit()

    kept = _patch_task(admin_user, task_id, {"name": "Renamed", "prompt": long_prompt})
    changed = _patch_task(admin_user, task_id, {"prompt": long_prompt + "y"})

    assert kept.status_code == 200
    assert changed.status_code == 400


def test_a_task_keeps_the_picks_whose_name_its_prompt_holds(
    admin_user: DATestUser,
) -> None:
    skill = {"type": "skill", "name": "pptx"}
    response = _create_task(
        admin_user,
        prompt="Make the deck with /pptx.",
        mentions=[skill, {"type": "skill", "name": "docx"}],
    )
    response.raise_for_status()
    task_id = UUID(response.json()["id"])

    created = response.json()["mentions"]
    renamed = _patch_task(admin_user, task_id, {"name": "Deck"}).json()["mentions"]
    kept = _patch_task(
        admin_user, task_id, {"prompt": "Make the slides with /pptx."}
    ).json()["mentions"]
    removed = _patch_task(admin_user, task_id, {"prompt": "Make the slides."}).json()[
        "mentions"
    ]

    assert created == [skill]
    assert renamed == [skill]
    assert kept == [skill]
    assert removed == []


def test_delete_of_a_missing_task_is_not_found(admin_user: DATestUser) -> None:
    assert _delete_task(admin_user, uuid4()).status_code == 404


def test_delete_task_is_idempotent_soft_delete(admin_user: DATestUser) -> None:
    response = _create_task(admin_user)
    response.raise_for_status()
    task_id = UUID(response.json()["id"])

    first = _delete_task(admin_user, task_id)
    assert first.status_code == 204

    second = _delete_task(admin_user, task_id)
    assert second.status_code == 204

    row = _get_task_row(task_id)
    assert row is not None, (
        "Row was hard-deleted; expected soft-delete to preserve the row"
    )
    assert row.deleted is True


def test_list_runs_pages_through_runs_with_the_same_started_at(
    admin_user: DATestUser,
) -> None:
    response = _create_task(admin_user)
    response.raise_for_status()
    task_id = UUID(response.json()["id"])
    with get_session_with_current_tenant() as db_session:
        runs = [
            insert_run(
                db_session=db_session,
                task_id=task_id,
                trigger_source=ScheduledTaskTriggerSource.MANUAL_RUN_NOW,
            )
            for _ in range(5)
        ]
        tied_at = runs[0].started_at
        for run in runs:
            run.started_at = tied_at
        db_session.commit()
        expected_ids = {str(run.id) for run in runs}

    seen: list[str] = []
    cursor: str | None = None
    while True:
        page = _list_runs(admin_user, task_id, cursor=cursor, limit=2)
        page.raise_for_status()
        body = page.json()
        seen.extend(item["id"] for item in body["items"])
        cursor = body["next_cursor"]
        if cursor is None:
            break

    assert sorted(seen) == sorted(expected_ids)


def test_list_runs_rejects_a_malformed_cursor(admin_user: DATestUser) -> None:
    response = _create_task(admin_user)
    response.raise_for_status()
    task_id = UUID(response.json()["id"])

    assert _list_runs(admin_user, task_id, cursor="not-a-cursor").status_code == 400


def test_blank_name_or_prompt_is_rejected_and_values_are_trimmed(
    admin_user: DATestUser,
) -> None:
    assert _create_task(admin_user, name="   ").status_code == 422
    assert _create_task(admin_user, prompt=" \n ").status_code == 422

    response = _create_task(admin_user, name="  Digest  ", prompt="  Summarize  ")
    response.raise_for_status()
    body = response.json()
    assert body["name"] == "Digest"
    assert body["prompt"] == "Summarize"
    assert _patch_task(admin_user, UUID(body["id"]), {"name": " "}).status_code == 422


def _insert_run_with_status(task_id: UUID, *statuses: ScheduledTaskRunStatus) -> UUID:
    with get_session_with_current_tenant() as db_session:
        run = insert_run(
            db_session=db_session,
            task_id=task_id,
            trigger_source=ScheduledTaskTriggerSource.MANUAL_RUN_NOW,
        )
        for status in statuses:
            mark_run_status(db_session=db_session, run_id=run.id, status=status)
        db_session.commit()
        return run.id


def _set_run_status(run_id: UUID, status: ScheduledTaskRunStatus) -> None:
    with get_session_with_current_tenant() as db_session:
        mark_run_status(db_session=db_session, run_id=run_id, status=status)
        db_session.commit()


def _view_run(
    user: DATestUser, task_id: UUID, run_id: UUID, revision: int
) -> httpx2.Response:
    return client.patch(
        _url(str(task_id), "runs", "viewed"),
        json={"revisions": {str(run_id): revision}},
        headers=user.headers,
        cookies=user.cookies,
    )


def _unviewed_run_count(user: DATestUser, task_id: UUID) -> int:
    response = client.get(_url(), headers=user.headers, cookies=user.cookies)
    response.raise_for_status()
    item = next(i for i in response.json()["items"] if i["id"] == str(task_id))
    return item["unviewed_run_count"]


def test_run_results_stay_unviewed_until_opened(
    admin_user: DATestUser, basic_user: DATestUser
) -> None:
    response = _create_task(admin_user, status=ScheduledTaskStatus.PAUSED)
    response.raise_for_status()
    task_id = UUID(response.json()["id"])

    with get_session_with_current_tenant() as db_session:
        skipped_id = insert_run(
            db_session=db_session,
            task_id=task_id,
            trigger_source=ScheduledTaskTriggerSource.MANUAL_RUN_NOW,
            status=ScheduledTaskRunStatus.SKIPPED,
        ).id
        db_session.commit()
    run_id = _insert_run_with_status(
        task_id, ScheduledTaskRunStatus.RUNNING, ScheduledTaskRunStatus.SUCCEEDED
    )
    assert _unviewed_run_count(admin_user, task_id) == 1
    count = client.get(
        _url("unviewed-count"), headers=admin_user.headers, cookies=admin_user.cookies
    )
    count.raise_for_status()
    assert count.json()["count"] >= 1

    runs = {run["id"]: run for run in _list_runs(admin_user, task_id).json()["items"]}
    assert runs[str(run_id)]["revision"] == 1
    assert runs[str(run_id)]["viewed_revision"] is None
    assert runs[str(skipped_id)]["revision"] == 0
    unviewed = _list_runs(admin_user, task_id, unviewed=True).json()["items"]
    assert [run["id"] for run in unviewed] == [str(run_id)]

    assert _view_run(admin_user, task_id, run_id, 2).status_code == 409
    assert _view_run(basic_user, task_id, run_id, 1).status_code == 404

    viewed = _view_run(admin_user, task_id, run_id, 1)
    viewed.raise_for_status()
    assert viewed.json()["items"][0]["viewed_revision"] == 1
    assert _unviewed_run_count(admin_user, task_id) == 0
    assert _list_runs(admin_user, task_id, unviewed=True).json()["items"] == []


def test_bulk_view_keeps_newer_run_results_unviewed(admin_user: DATestUser) -> None:
    response = _create_task(admin_user, status=ScheduledTaskStatus.PAUSED)
    response.raise_for_status()
    task_id = UUID(response.json()["id"])

    run_id = _insert_run_with_status(
        task_id,
        ScheduledTaskRunStatus.RUNNING,
        ScheduledTaskRunStatus.FAILED,
    )
    bulk = client.patch(
        _url(str(task_id), "runs", "viewed"),
        json={"revisions": {str(run_id): 1}},
        headers=admin_user.headers,
        cookies=admin_user.cookies,
    )
    bulk.raise_for_status()
    assert [run["viewed_revision"] for run in bulk.json()["items"]] == [1]
    assert _unviewed_run_count(admin_user, task_id) == 0

    _set_run_status(run_id, ScheduledTaskRunStatus.RUNNING)
    _set_run_status(run_id, ScheduledTaskRunStatus.SUCCEEDED)
    assert _unviewed_run_count(admin_user, task_id) == 1

    stale = client.patch(
        _url(str(task_id), "runs", "viewed"),
        json={"revisions": {str(run_id): 1}},
        headers=admin_user.headers,
        cookies=admin_user.cookies,
    )
    stale.raise_for_status()
    assert _unviewed_run_count(admin_user, task_id) == 1


def test_list_shows_latest_run_of_each_task(admin_user: DATestUser) -> None:
    task_ids = []
    for _ in range(2):
        response = _create_task(admin_user, status=ScheduledTaskStatus.PAUSED)
        response.raise_for_status()
        task_ids.append(UUID(response.json()["id"]))
    first, second = task_ids
    _insert_run_with_status(first, ScheduledTaskRunStatus.RUNNING)
    latest_id = _insert_run_with_status(first, ScheduledTaskRunStatus.RUNNING)
    with get_session_with_current_tenant() as db_session:
        latest = db_session.get_one(ScheduledTaskRun, latest_id)
        latest.started_at += timedelta(minutes=1)
        db_session.commit()

    response = client.get(
        _url(), headers=admin_user.headers, cookies=admin_user.cookies
    )
    response.raise_for_status()
    items = {item["id"]: item for item in response.json()["items"]}
    assert items[str(first)]["last_run"]["id"] == str(latest_id)
    assert items[str(second)]["last_run"] is None

    detail = client.get(
        _url(str(first)), headers=admin_user.headers, cookies=admin_user.cookies
    )
    detail.raise_for_status()
    assert detail.json()["last_run"]["id"] == str(latest_id)


def test_a_paused_task_rejects_a_cron_with_no_future_run(
    admin_user: DATestUser,
) -> None:
    response = _create_task(admin_user, status=ScheduledTaskStatus.PAUSED)
    response.raise_for_status()
    task_id = UUID(response.json()["id"])

    patch = _patch_task(
        admin_user,
        task_id,
        {"editor_mode": "advanced", "editor_payload": {"cron": "0 0 30 2 *"}},
    )
    assert patch.status_code == 400
    assert "no run in the next 10 years" in patch.json()["detail"]


def test_a_schedule_faster_than_the_minimum_interval_is_refused(
    admin_user: DATestUser,
) -> None:
    """The API and the agent tools save through the same check, so a user
    cannot fill the run history with a fire each minute."""
    too_fast = _create_task(admin_user, editor_payload={"unit": "minutes", "every": 5})
    assert too_fast.status_code == 400
    assert "at most one time every 60 minutes" in too_fast.json()["detail"]
    cron = _create_task(
        admin_user,
        editor_mode="advanced",
        editor_payload={"cron": "*/5 * * * *"},
    )
    assert cron.status_code == 400

    created = _create_task(admin_user, editor_payload={"unit": "minutes", "every": 60})
    created.raise_for_status()
    patch = _patch_task(
        admin_user,
        UUID(created.json()["id"]),
        {
            "editor_mode": "interval",
            "editor_payload": {"unit": "minutes", "every": 1},
        },
    )
    assert patch.status_code == 400
    assert "at most one time every 60 minutes" in patch.json()["detail"]


def _preview(
    user: DATestUser,
    editor_mode: str,
    editor_payload: dict[str, Any],
    timezone: str = "UTC",
) -> httpx2.Response:
    return client.post(
        _url("schedule-preview"),
        json={
            "editor_mode": editor_mode,
            "editor_payload": editor_payload,
            "timezone": timezone,
        },
        headers=user.headers,
        cookies=user.cookies,
    )


def test_a_schedule_preview_gives_the_runs_that_a_save_would_store(
    admin_user: DATestUser,
) -> None:
    payload = {"time_of_day": "09:00", "weekdays": [1, 2, 3, 4, 5]}
    preview = _preview(admin_user, "daily_weekly", payload, "America/Los_Angeles")
    preview.raise_for_status()
    created = _create_task(
        admin_user,
        editor_mode="daily_weekly",
        editor_payload=payload,
        timezone="America/Los_Angeles",
    )
    created.raise_for_status()
    after = datetime.now(tz=ZoneInfo("UTC"))

    def ahead(runs: list[str]) -> list[str]:
        return [run for run in runs if datetime.fromisoformat(run) > after]

    # A fire between the two requests leaves the window of the preview
    # first; the runs that are still ahead must agree.
    previewed, stored = (
        ahead(preview.json()["next_runs"]),
        ahead(created.json()["next_runs"]),
    )
    assert preview.json()["error"] is None
    assert (
        preview.json()["human_readable_schedule"]
        == created.json()["human_readable_schedule"]
    )
    assert len(previewed) >= 2
    assert previewed == stored[: len(previewed)]


def test_a_schedule_preview_describes_a_cron_schedule(admin_user: DATestUser) -> None:
    preview = _preview(admin_user, "advanced", {"cron": "30 8 * * 1"}, "Asia/Tokyo")
    preview.raise_for_status()
    body = preview.json()

    assert body["error"] is None
    assert body["human_readable_schedule"] == "Every week on Monday at 8:30 AM"
    local_runs = [
        datetime.fromisoformat(run).astimezone(ZoneInfo("Asia/Tokyo"))
        for run in body["next_runs"]
    ]
    assert [b - a for a, b in pairwise(local_runs)] == [timedelta(days=7)] * 2
    assert all(
        (run.isoweekday(), run.hour, run.minute) == (1, 8, 30) for run in local_runs
    )


def test_an_interval_preview_counts_from_now(admin_user: DATestUser) -> None:
    before = datetime.now(tz=ZoneInfo("UTC"))
    preview = _preview(admin_user, "interval", {"unit": "minutes", "every": 75})
    preview.raise_for_status()
    after = datetime.now(tz=ZoneInfo("UTC"))
    runs = [datetime.fromisoformat(run) for run in preview.json()["next_runs"]]

    assert preview.json()["human_readable_schedule"] == "Every 75 minutes"
    assert [b - a for a, b in pairwise(runs)] == [timedelta(minutes=75)] * 2
    step = timedelta(minutes=75)
    assert (
        before.replace(second=0, microsecond=0) + step
        <= runs[0]
        <= after.replace(second=0, microsecond=0) + step
    )


@pytest.mark.parametrize(
    ("editor_mode", "editor_payload", "error"),
    [
        (
            "advanced",
            {"cron": "0 9 * * 8"},
            "The day of week field '8' is not valid. Use 0-7 or SUN-SAT.",
        ),
        (
            "advanced",
            {"cron": "0 25 * * *"},
            "The hour field '25' is not valid. Use 0-23.",
        ),
        (
            "advanced",
            {"cron": "0 9 * *"},
            "Cron expression must have exactly 5 fields",
        ),
        (
            "advanced",
            {"cron": "0 9 30 2 *"},
            "The schedule has no run in the next 10 years. Onyx looks 10 years ahead.",
        ),
        (
            "interval",
            {"unit": "days", "every": 2},
            "time_of_day is required when unit == 'days'",
        ),
    ],
)
def test_a_schedule_preview_gives_the_reason_that_a_save_refuses(
    admin_user: DATestUser,
    editor_mode: str,
    editor_payload: dict[str, Any],
    error: str,
) -> None:
    preview = _preview(admin_user, editor_mode, editor_payload)
    preview.raise_for_status()

    assert preview.json() == {
        "human_readable_schedule": None,
        "next_runs": [],
        "error": error,
        "min_interval_minutes": 60,
    }
    assert _create_task(
        admin_user, editor_mode=editor_mode, editor_payload=editor_payload
    ).status_code in (400, 422)


def test_a_schedule_preview_rejects_an_unknown_mode_or_timezone(
    admin_user: DATestUser,
) -> None:
    assert _preview(admin_user, "yearly", {"cron": "0 9 * * *"}).status_code == 422
    assert (
        _preview(
            admin_user, "advanced", {"cron": "0 9 * * *"}, "Mars/Olympus_Mons"
        ).status_code
        == 422
    )


def test_a_run_approves_with_the_auto_approve_model(
    admin_user: DATestUser, mock_llm: MockLLMScript
) -> None:
    """Each run's chat uses Auto approvals; the automation has no setting."""
    nonce = uuid4().hex
    mock_llm.conversation(
        nonce,
        Reply(text="Done."),
        conditions=RequestConditions(prompt_contains=[nonce]),
    )
    task_id = ScheduledTaskManager.create_paused(f"Check it. {nonce}", admin_user)
    _created_task_ids.append(UUID(task_id))
    run = ScheduledTaskManager.run_and_wait(task_id, admin_user)
    assert run["status"] == ScheduledTaskRunStatus.SUCCEEDED.value, run
    chat = client.get(
        f"{API_SERVER_URL}/chat/get-chat-session/{run['chat_session_id']}",
        headers=admin_user.headers,
    )
    chat.raise_for_status()
    assert chat.json()["tool_options"]["approval_mode"] == "auto"
