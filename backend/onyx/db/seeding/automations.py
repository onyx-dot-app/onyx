from datetime import datetime, timedelta
from uuid import UUID

from pydantic import BaseModel

from onyx.db.enums import ScheduledTaskRunStatus as RunStatus
from onyx.db.enums import ScheduledTaskStatus as Status
from onyx.db.enums import ScheduledTaskTriggerSource as Source
from onyx.db.seeding.models import DemoAutomation, MockRun, SeedPreset
from onyx.integrations.models import ActionSettings
from onyx.scheduled_tasks.models import EditorSchedule, RunSummary
from onyx.scheduled_tasks.operations import NEXT_RUNS_PREVIEW_COUNT
from onyx.scheduled_tasks.schedule import (
    AdvancedPayload,
    DailyWeeklyPayload,
    IntervalPayload,
    compile_to_rrule,
    cron_schedule_rrule,
    decode_editor_state,
    describe_rrule,
    next_fires,
    rrule_to_cron,
)
from onyx.server.features.scheduled_tasks.models import TaskIntegrationProblem
from onyx.server.features.scheduled_tasks.models import (
    TaskIntegrationProblemKind as Problem,
)
from onyx.tools.models import IntegrationLinkConfiguration


class Automation(BaseModel):
    name: str
    prompt: str
    answer: str
    schedule: EditorSchedule | None = EditorSchedule(
        "daily_weekly", DailyWeeklyPayload(time_of_day="09:00")
    )
    status: Status = Status.ACTIVE
    run: RunStatus | None = None
    problems: list[TaskIntegrationProblem] = []


AUTOMATIONS = {
    "dev-task-0": Automation(
        name="Morning digest",
        prompt="Summarize overnight activity and list urgent follow-ups.",
        answer="Three overnight alerts cleared. **Follow up** with Support on the remaining sign-in issue before 10 AM.",
        run=RunStatus.SUCCEEDED,
    ),
    "dev-task-1": Automation(
        name="Weekly pipeline review",
        prompt="Compare open deals against last Monday and flag changes.",
        answer="Two opportunities advanced to review. The renewal for Northwind is still missing an owner.",
        schedule=EditorSchedule(
            "daily_weekly", DailyWeeklyPayload(time_of_day="09:00", weekdays=[1])
        ),
        run=RunStatus.FAILED,
    ),
    "dev-task-2": Automation(
        name="Support queue recap",
        prompt="Group new tickets by severity and highlight owners.",
        answer="12 tickets arrived. Two are urgent, both assigned to the identity team. The remaining ten are routine requests.",
        status=Status.PAUSED,
        run=RunStatus.SKIPPED,
        problems=[
            TaskIntegrationProblem(
                kind=Problem.NEEDS_SIGN_IN,
                name="Northwind CRM",
                integration_id=9860000303,
            )
        ],
    ),
    "dev-task-3": Automation(
        name="Launch retrospective",
        prompt="Collect launch feedback and summarize open questions.",
        answer="Launch feedback favors the new navigation. Confirm keyboard shortcuts and finish the accessibility review.",
        status=Status.COMPLETED,
        schedule=None,
        run=RunStatus.SUCCEEDED,
    ),
    "dev-task-4": Automation(
        name="Design handoff",
        prompt="List new review requests with links to the latest drafts.",
        answer="The sidebar and mobile layout are ready for review. The empty state still needs copy.",
    ),
    "dev-task-5": Automation(
        name="Alert monitor",
        prompt="Summarize new alerts and group duplicate events.",
        answer="Four alerts share one cause. The staging database ran out of connections during a deploy.",
        schedule=EditorSchedule("interval", IntervalPayload(unit="minutes", every=15)),
        run=RunStatus.RUNNING,
    ),
    "dev-task-6": Automation(
        name="Invoice audit",
        prompt="Check recent invoices for missing tax codes.",
        answer="Invoices 101 and 104 are missing tax codes. Confirm the billing region with Finance.",
        schedule=EditorSchedule("interval", IntervalPayload(unit="hours", every=1)),
        run=RunStatus.QUEUED,
    ),
    "dev-task-7": Automation(
        name="Status report",
        prompt="Draft this week's status report for approval.",
        answer="The team shipped the import wizard. Next week we will test larger files and resolve two accessibility issues.",
        schedule=EditorSchedule("advanced", AdvancedPayload(cron="0 9 * * 5")),
        run=RunStatus.AWAITING_APPROVAL,
    ),
    "dev-task-8": Automation(
        name="Backlog cleanup",
        prompt="Find stale issues and suggest labels.",
        answer="Five issues have had no activity for 90 days. Review them with the component owners before closing.",
        schedule=EditorSchedule(
            "interval", IntervalPayload(unit="days", every=3, time_of_day="09:00")
        ),
        status=Status.PAUSED,
        run=RunStatus.CANCELLED,
    ),
    "dev-task-9": Automation(
        name="Contract renewal reminder",
        prompt="List contracts expiring in the next month.",
        answer="Two contracts renew this month. Ask Procurement for quotes and confirm seat counts with the owners.",
        status=Status.PAUSED,
        problems=[
            TaskIntegrationProblem(
                kind=Problem.NEEDS_ADMIN, name="Drive search", integration_id=9860000306
            ),
            TaskIntegrationProblem(
                kind=Problem.NO_ACCESS, name="Payroll", integration_id=9860000304
            ),
            TaskIntegrationProblem(
                kind=Problem.REMOVED,
                name="Legacy archive",
                removed_id=9860000400,
                integration_id=None,
            ),
        ],
    ),
}


def _run(
    task_id: str,
    index: int,
    status: RunStatus,
    started: datetime,
    report: UUID | None,
    *,
    latest: bool,
) -> RunSummary:
    failed = status == RunStatus.FAILED
    success = status == RunStatus.SUCCEEDED
    unread = latest and (
        status == RunStatus.AWAITING_APPROVAL
        or (success and AUTOMATIONS[task_id].status == Status.ACTIVE)
    )
    return RunSummary(
        id=f"dev-run-{task_id.removeprefix('dev-task-')}{index:03d}",
        status=status,
        trigger_source=Source.MANUAL_RUN_NOW
        if not index and status in (RunStatus.QUEUED, RunStatus.FAILED)
        else Source.SCHEDULED,
        started_at=started,
        finished_at=started + timedelta(seconds=42) if status.is_terminal() else None,
        chat_session_id=str(report) if success and report else None,
        summary=AUTOMATIONS[task_id].answer
        if success
        else "The source could not be reached."
        if failed
        else None,
        skip_reason="Sign in to Northwind CRM to continue."
        if status == RunStatus.SKIPPED
        else None,
        error_class="ConnectionError" if failed else None,
        error_detail="Connection timed out. No changes were made." if failed else None,
        revision=1,
        viewed_revision=None if unread else 1,
    )


def _manual(run: MockRun) -> RunSummary:
    return RunSummary(
        id=str(run.chat_session_id),
        status=RunStatus.SUCCEEDED,
        trigger_source=Source.MANUAL_RUN_NOW,
        started_at=run.started_at,
        finished_at=run.finished_at,
        chat_session_id=str(run.chat_session_id),
        summary=run.summary,
        skip_reason=None,
        error_class=None,
        error_detail=None,
        revision=1,
        viewed_revision=1,
    )


def _history_starts(
    rule: str, created: datetime, seeded_at: datetime, count: int
) -> list[datetime]:
    # All recurring examples have a fixed UTC cadence. Limit the lookup to
    # one page, even for the 15-minute interval.
    first = next_fires(rule, "UTC", created, 2)
    if len(first) < 2:
        return first
    cadence = first[1] - first[0]
    after = seeded_at - timedelta(minutes=1) - count * cadence
    return next_fires(rule, "UTC", after, count)


def automation_views(
    preset: SeedPreset,
    seeded_at: datetime,
    now: datetime,
    choices: dict[str, str],
    reports: dict[str, UUID],
    runs: list[MockRun],
) -> list[DemoAutomation]:
    """Project the same task and run models as the scheduler without writing to its tables."""
    result = []
    count = 41 if preset == "large" else 5
    for key, task in AUTOMATIONS.items():
        # The longest recurring interval is one week.
        created = (
            seeded_at - timedelta(weeks=count + 1)
            if task.schedule
            else seeded_at - timedelta(days=2)
        ).replace(minute=0, second=0, microsecond=0)
        status = task.status
        if status != Status.COMPLETED:
            if preset == "restricted" or choices.get(key) == "Paused":
                status = Status.PAUSED
            elif choices.get(key) == "Ready":
                status = Status.ACTIVE
        rule = (
            compile_to_rrule(task.schedule.payload, "UTC", created)
            if task.schedule
            else cron_schedule_rrule("0 9 * * *", False, "UTC", created)
        )
        mode = task.schedule.mode if task.schedule else "advanced"
        fires = next_fires(rule, "UTC", now, NEXT_RUNS_PREVIEW_COUNT)
        history = [_manual(run) for run in runs if run.task_id == key]
        last = RunStatus.FAILED if preset == "degraded" else task.run
        if last:
            starts = _history_starts(rule, created, seeded_at, count)
            for i, started in enumerate(reversed(starts)):
                outcome = (
                    last
                    if i == 0
                    else RunStatus.SUCCEEDED
                    if i % 3
                    else RunStatus.FAILED
                )
                history.append(
                    _run(key, i, outcome, started, reports.get(key), latest=not history)
                )
        result.append(
            DemoAutomation(
                id=key,
                name=task.name,
                prompt=task.prompt,
                status=status,
                rrule=rule,
                timezone="UTC",
                editor_mode=mode,
                editor_state=decode_editor_state(rule, mode),
                persona_id=None,
                model_configuration_id=None,
                model_name=None,
                human_readable_schedule=describe_rrule(rule, "UTC"),
                cron_expression=rrule_to_cron(rule),
                next_runs=fires,
                next_run_at=next(iter(fires), None),
                pending_dispatch_at=next(iter(fires), None),
                created_at=created,
                updated_at=seeded_at,
                history=history,
                last_run=next(iter(history), None),
                unviewed_run_count=sum(
                    row.viewed_revision != row.revision for row in history
                ),
                integration_problems=task.problems,
                integrations=[
                    IntegrationLinkConfiguration(
                        integration_id=issue.integration_id,
                        action_settings=ActionSettings(),
                    )
                    for issue in task.problems
                    if issue.integration_id is not None
                ],
            )
        )
    return result
