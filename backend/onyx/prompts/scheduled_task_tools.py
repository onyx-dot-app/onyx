_RUN_FACTS = (
    "Each run starts a new chat with the prompt, uses the default agent with "
    "the user's integrations, and shows its results on the task page, where "
    "the user can open, edit, pause and delete the task."
)

_CREATE_STEPS = """## Before you create a task

Find what each run does (sources, work and output), the schedule, and when to stop. If the request is only a start, such as "Create an automation that", ask in one sentence what the task must do. Ask more only when an answer changes the task and you cannot infer it: use the question tool one time, with at most three multiple-choice questions (schedule, output, when to stop), each with a recommended option. Ask about when to stop only when the request suggests an end but does not give one. A daily or weekly task without a time runs at 9:00 AM. Do not ask about integrations or ask the user to confirm a plan: the approval card is the confirmation.

Write a prompt that a new chat can run with no other context. Nobody can answer a question during a run. State the goal, the sources and a time window that matches the schedule, such as "in the last 24 hours" for a daily task. A run does not know when the previous run was, so do not write "since the last run" or fixed dates. State the output and what to do when there is nothing to report. Do not write date or cron calculations in the reply, before or after the tool call: the card shows the schedule."""

_APPROVAL_FACTS = (
    "The user approves each new task before it is saved. The result gives the "
    "task ID, the schedule in words, the next run time and the task page link. "
    "Tell the user the next run time from the result."
)

CRON_CREATE_DESCRIPTION = f"""Schedule a prompt to run later, one time or on a recurring schedule. {_RUN_FACTS}

The cron is a standard 5-field cron in the user's local time zone: minute hour day-of-month month day-of-week. "0 9 * * *" runs at 9:00 in the user's time zone.

## One-time tasks (recurring: false)

For "remind me at X" or "at <time>, do Y" requests. Pin the minute, hour, day of month and month:
  "remind me at 2:30pm today to check the deploy" → cron: "30 14 <today's day of month> <today's month> *", recurring: false
The task runs at the next match of the cron, then completes.

## Recurring tasks (recurring: true, the default)

For "every N minutes", "every hour" or "weekdays at 9am" requests:
  "*/30 * * * *" (every 30 minutes), "0 * * * *" (hourly), "0 9 * * 1-5" (weekdays at 9:00)

A recurring task runs at each match until the user pauses or deletes it. To stop it on its own, set until (the last date with a run) or count (the number of runs), not both. Every task is saved and keeps running across sessions.

{_CREATE_STEPS}

{_APPROVAL_FACTS}"""

CRON_CREATE_CRON_DESCRIPTION = (
    'Standard 5-field cron in the user\'s local time: "M H DoM Mon DoW" (for '
    'example "*/5 * * * *" = every 5 minutes, "30 14 28 2 *" = Feb 28 at '
    "2:30pm)."
)
_PROMPT_FACTS = (
    "The prompt that each run sends to a new chat. Write a complete request "
    "that makes sense without this conversation."
)
CRON_CREATE_PROMPT_DESCRIPTION = (
    f"{_PROMPT_FACTS} Start with a short first line that names the task, such "
    'as "Competitor news digest": that line becomes the task name.'
)
CRON_CREATE_RECURRING_DESCRIPTION = (
    "true (default): run at each match of the cron. false: run one time, at "
    "the next match."
)
CRON_CREATE_UNTIL_DESCRIPTION = (
    "Optional, recurring only: the last date with a run, YYYY-MM-DD in the "
    "user's local time. Leave it out to run until the user stops the task."
)
CRON_CREATE_COUNT_DESCRIPTION = (
    "Optional, recurring only: the number of runs, after which the task "
    "completes. Leave it out to run until the user stops the task."
)
CRON_CREATE_DURABLE_DESCRIPTION = (
    "Accepted for compatibility: every task is saved and survives restarts."
)

CRON_LIST_DESCRIPTION = (
    "List the user's scheduled tasks, each with its ID, schedule, next run "
    "time, status and latest run."
)

CRON_DELETE_DESCRIPTION = (
    "Delete a scheduled task. The task stops running; its past runs stay "
    "available to the user."
)
CRON_DELETE_ID_DESCRIPTION = "Task ID from CronCreate or CronList."

AUTOMATIONS_CREATE_DESCRIPTION = f"""Create a scheduled task that runs a prompt on a schedule, one time or recurring. {_RUN_FACTS}

The schedule is an RFC 5545 recurrence in local time. A one-time task uses COUNT=1. To stop a recurring task on its own, add UNTIL or COUNT.

{_CREATE_STEPS}

{_APPROVAL_FACTS}"""

AUTOMATIONS_TITLE_DESCRIPTION = "Short name of the task."
AUTOMATIONS_PROMPT_DESCRIPTION = _PROMPT_FACTS
AUTOMATIONS_SCHEDULE_DESCRIPTION = (
    "RRULE lines with an optional DTSTART, or a VEVENT, for example "
    '"DTSTART;TZID=America/New_York:20260105T090000\nRRULE:FREQ=WEEKLY;'
    'BYDAY=MO,WE,FR". A TZID on DTSTART sets the time zone. Without DTSTART '
    "the schedule starts now. Supported rule parts: FREQ (MINUTELY, HOURLY, "
    "DAILY, WEEKLY, MONTHLY or YEARLY), INTERVAL, COUNT, UNTIL, BYMINUTE, "
    "BYHOUR, BYDAY (also with an ordinal, such as -1FR), BYMONTHDAY and BYMONTH."
)
AUTOMATIONS_TIMEZONE_DESCRIPTION = (
    "IANA time zone of the schedule's local times, such as "
    "America/Los_Angeles. Default: the user's time zone."
)
AUTOMATIONS_TIMING_MODE_DESCRIPTION = (
    "exact_schedule or flexible_schedule; each run starts within a few minutes "
    "of its scheduled time."
)
AUTOMATIONS_TRIGGERS_DESCRIPTION = (
    "Event triggers. Tasks run on their schedule, so give no triggers."
)
AUTOMATIONS_DTSTART_OFFSET_DESCRIPTION = (
    "Accepted for compatibility: the start comes from DTSTART in schedule."
)
AUTOMATIONS_ID_DESCRIPTION = "Task ID from automations_create or automations_peek."

AUTOMATIONS_UPDATE_DESCRIPTION = (
    "Change a scheduled task: its title, prompt, schedule or time zone. "
    "is_enabled false pauses the task and true resumes it; a resumed task "
    "whose schedule has no more runs becomes finished. Each argument that you "
    "leave out keeps its value."
)
# The update takes the create's arguments; their descriptions are on
# automations_create, which keeps each turn's tool definitions small.
AUTOMATIONS_UPDATE_PROMPT_DESCRIPTION = "New prompt for each run."
AUTOMATIONS_UPDATE_SCHEDULE_DESCRIPTION = (
    "New schedule, in the form that automations_create takes."
)
AUTOMATIONS_UPDATE_TIMEZONE_DESCRIPTION = "New IANA time zone of the schedule."
AUTOMATIONS_UPDATE_COMPATIBILITY_DESCRIPTION = "Accepted as in automations_create."
AUTOMATIONS_ENABLED_DESCRIPTION = "false pauses the task; true resumes it."

AUTOMATIONS_PEEK_DESCRIPTION = (
    "Find the user's scheduled tasks. Without jawbone_id, it lists every task. "
    "With jawbone_id, it gives that task with its latest run and result."
)
AUTOMATIONS_PEEK_ID_DESCRIPTION = (
    "Task ID to read its latest run and result. Omit to list the tasks."
)

AUTOMATIONS_RUN_NOW_DESCRIPTION = (
    "Start a run of a scheduled task now, also of a paused task. The schedule "
    "stays the same. The run's results show on the task page."
)
