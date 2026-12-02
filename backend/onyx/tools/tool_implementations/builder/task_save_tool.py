"""scheduled_task_save: create a scheduled task, or change one of the user's
tasks, after the user approves it on the approval card. The checks and the
save are the task routes'."""

from datetime import UTC, datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import JsonValue, ValidationError
from sqlalchemy.orm import Session

from onyx.db.models import User
from onyx.db.scheduled_task import get_scheduled_task
from onyx.integrations.craft import list_task_integration_views, validate_task_links
from onyx.integrations.models import LinkValue
from onyx.server.features.scheduled_tasks.api import (
    ScheduledTaskCreate,
    ScheduledTaskPatch,
    create_task,
    patch_task,
)
from onyx.server.features.scheduled_tasks.schedule import (
    EDITOR_PAYLOAD_MODELS,
    DailyWeeklyPayload,
    IntervalPayload,
    compile_to_cron,
    human_readable,
)
from onyx.tools.constants import BUILDER_LOOKUP_TOOL_NAME, SCHEDULED_TASK_SAVE_TOOL_NAME
from onyx.tools.models import IntegrationLinkConfiguration
from onyx.tools.tool_implementations.builder.base import SAVE_OUTCOMES, SaveTool
from onyx.tools.tool_implementations.builder.errors import BuilderError, refusal
from onyx.tools.tool_implementations.builder.models import TaskSaveArgs

DESCRIPTION = f"""Create a scheduled task, or change one of the user's tasks, \
such as its prompt or schedule, or pause or resume it. A task runs its prompt \
as a new chat at each scheduled time. {SAVE_OUTCOMES}

Rules:
- Create: omit task_id; give name, prompt, editor_mode, editor_payload and \
timezone.
- Update: give the task_id from {BUILDER_LOOKUP_TOOL_NAME}(kind="tasks") and \
only the fields that change. integrations replaces the full set.
- The schedule is in the user's local time; timezone is the user's IANA time \
zone. If you do not know it, ask the user. editor_mode "interval": \
{{"unit": "minutes"|"hours"|"days", "every": n, "time_of_day": "HH:MM" (days \
only)}}. editor_mode "daily_weekly": {{"time_of_day": "HH:MM", "weekdays": \
[0-6]}}, where 0 is Sunday and an empty list is every day.
- integrations: ids from {BUILDER_LOOKUP_TOOL_NAME}(kind="integrations"). \
action_settings is {{"default": v, "actions": {{"<action key>": v}}}} with v \
"inherit", "ask" or "blocked". Only the user can set "allow".

Create example:
{{"name": "Zendesk digest", "prompt": "List the Zendesk tickets opened since \
the last run, grouped by priority.", "editor_mode": "daily_weekly", \
"editor_payload": {{"time_of_day": "08:00", "weekdays": [1, 2, 3, 4, 5]}}, \
"timezone": "America/Los_Angeles", "integrations": [{{"integration_id": 7, \
"action_settings": {{"default": "inherit", "actions": {{}}}}}}]}}

Update example (pause):
{{"task_id": "<id>", "status": "paused"}}"""


def _utc_payload(
    payload: IntervalPayload | DailyWeeklyPayload, zone: ZoneInfo
) -> dict[str, JsonValue]:
    """The payload in UTC, at today's offset, as the task form converts it."""
    data: dict[str, JsonValue] = payload.model_dump()
    if isinstance(payload, IntervalPayload) and payload.unit != "days":
        return data
    if payload.time_of_day is None:
        raise RuntimeError("A days or daily_weekly payload has a time_of_day")
    hour, minute = map(int, payload.time_of_day.split(":"))
    local = datetime.now(zone).replace(hour=hour, minute=minute, second=0)
    utc = local.astimezone(UTC)
    data["time_of_day"] = f"{utc:%H:%M}"
    if isinstance(payload, DailyWeeklyPayload):
        shift = (utc.date() - local.date()).days
        data["weekdays"] = sorted({(day + shift) % 7 for day in payload.weekdays})
    return data


def _allows(link: IntegrationLinkConfiguration) -> bool:
    settings = link.action_settings
    return (
        settings.default is LinkValue.ALLOW
        or LinkValue.ALLOW in settings.actions.values()
    )


class ScheduledTaskSaveTool(SaveTool[TaskSaveArgs]):
    arguments = TaskSaveArgs

    def __init__(self, user: User, timezone: str | None = None) -> None:
        super().__init__(user)
        self.timezone = timezone

    @property
    def name(self) -> str:
        return SCHEDULED_TASK_SAVE_TOOL_NAME

    @property
    def display_name(self) -> str:
        return "Save scheduled task"

    @property
    def description(self) -> str:
        if self.timezone is None:
            return DESCRIPTION
        return f"{DESCRIPTION}\n\nThe user's browser time zone is {self.timezone}."

    def _request(
        self, db_session: Session, args: TaskSaveArgs
    ) -> tuple[ScheduledTaskCreate | ScheduledTaskPatch, dict[str, JsonValue]]:
        """The route's request, and the card."""
        card: dict[str, JsonValue] = {}
        if args.task_id is not None:
            card["Task"] = get_scheduled_task(
                db_session=db_session, task_id=args.task_id, user_id=self.user.id
            ).name
        utc_payload = None
        if (args.editor_mode is None) != (args.editor_payload is None):
            raise refusal(
                BuilderError(
                    field="editor_mode",
                    message="Give editor_mode and editor_payload together.",
                )
            )
        if args.editor_mode is not None and args.editor_payload is not None:
            try:
                zone = ZoneInfo(args.timezone or "")
            except (ZoneInfoNotFoundError, ValueError) as error:
                raise refusal(
                    BuilderError(field="timezone", message="Give an IANA time zone.")
                ) from error
            try:
                local = EDITOR_PAYLOAD_MODELS[args.editor_mode].model_validate(
                    args.editor_payload
                )
            except ValidationError as error:
                raise refusal(error) from error
            if not isinstance(local, IntervalPayload | DailyWeeklyPayload):
                raise RuntimeError("editor_mode is interval or daily_weekly")
            utc_payload = _utc_payload(local, zone)
            card["Schedule"] = (
                f"{human_readable(compile_to_cron(local))} ({args.timezone})"
            )
        fields: dict[str, JsonValue] = {
            key: value
            for key, value in {
                "name": args.name,
                "prompt": args.prompt,
                "editor_mode": args.editor_mode,
                "editor_payload": utc_payload,
                "status": args.status.upper() if args.status else None,
            }.items()
            if value is not None
        }
        links = args.integrations
        if args.task_id is not None and not fields and links is None:
            raise refusal(BuilderError(message="An update must change a field."))
        try:
            request = (
                ScheduledTaskCreate.model_validate({**fields, "integrations": links})
                if args.task_id is None
                else ScheduledTaskPatch.model_validate(
                    {**fields, "integrations": links}
                )
            )
        except ValidationError as error:
            raise refusal(error) from error
        card |= {
            "Name": args.name,
            "Status": args.status,
            "Prompt": request.prompt,
        }
        if links is not None:
            card["Integrations"] = self._links(db_session, args, links)
        return request, {key: value for key, value in card.items() if value is not None}

    def _links(
        self,
        db_session: Session,
        args: TaskSaveArgs,
        links: list[IntegrationLinkConfiguration],
    ) -> dict[str, JsonValue]:
        allowing = [link.integration_id for link in links if _allows(link)]
        if allowing:
            raise refusal(
                BuilderError(
                    field="integrations",
                    message=f"The settings of integrations {allowing} use allow. Use "
                    "inherit, ask or blocked; only the user can set allow, in the "
                    "task editor.",
                )
            )
        catalog = {
            view.id: view.name
            for view in list_task_integration_views(db_session, self.user, args.task_id)
        }
        outside = [
            link.integration_id for link in links if link.integration_id not in catalog
        ]
        if outside:
            raise refusal(
                BuilderError(
                    field="integrations",
                    message=f"The task cannot use integrations {outside}. Use only "
                    f'ids that {BUILDER_LOOKUP_TOOL_NAME}(kind="integrations") '
                    "returns.",
                )
            )
        validate_task_links(db_session, self.user, links)
        return {
            f"{catalog[link.integration_id]} ({link.integration_id})": link.action_settings.model_dump(
                mode="json"
            )
            for link in links
        }

    def card(self, db_session: Session, args: TaskSaveArgs) -> dict[str, JsonValue]:
        return self._request(db_session, args)[1]

    def save(self, db_session: Session, args: TaskSaveArgs) -> dict[str, JsonValue]:
        request, _ = self._request(db_session, args)
        if isinstance(request, ScheduledTaskCreate):
            task = create_task(request=request, user=self.user, db_session=db_session)
        elif args.task_id is not None:
            task = patch_task(
                task_id=args.task_id,
                request=request,
                user=self.user,
                db_session=db_session,
            )
        else:
            raise RuntimeError("An update has a task_id")
        return task.model_dump(
            mode="json", include={"id", "name", "status", "next_run_at"}
        ) | {"schedule": f"{task.human_readable_schedule} (UTC)"}
