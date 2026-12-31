# Scheduled Tasks

> A user schedules a prompt to run on a timer. Each fire creates a new hidden
> chat owned by the user, runs one chat turn of the default agent with nobody
> watching, and records a run row that the user opens later as a chat.

**Verified against:** `0135795fdf` (2026-11-20)
**Edition:** CE

---

## User experience

The UI calls a task an **automation** (rail item, pages, notifications,
`/app/automations/**`). Code, the API (`/api/scheduled-tasks`), the tables and
the i18n keys (`scheduledTasks.*`) keep the scheduled-task names.

A user opens the Automations window of the app rail (`/app/automations`; the old
`/app/scheduled-tasks/**` paths redirect in `web/next.config.js`;
`ScheduledTasksSidebarContent` lists the tasks under Explore Automations;
`ScheduledTasksPage` lists them with search, the last run status and time
(`sections/scheduledTasks/StatusBadges.tsx:LastRunBadge`, with the Dropped and Stopped early
states of the run history), without the unviewed dot; the sidebar mutes paused and
completed tasks), selects New Automation or one of the
suggestions on the page (`lib/scheduledTasks/templates.ts`, which open
`/app/automations/new?template=<id>` with a name, prompt and daily or weekly schedule filled
in; a pill per category picks the suggestions that the page shows, and a search
shows matches from every category. A suggestion can name a catalog product,
such as Slack or Gmail, that the form shows as a row of the integration list
with Connect, or as not available, when the task list does not show it:
`TaskActionPolicies` `suggested`) or Duplicate in a task's menu (`/app/automations/new?duplicate=<task_id>` fills the
new-task form with "Copy of" the name, the prompt, the schedule, or its cron form when the editor
cannot show it (the default when there is no cron form of at most 256 characters), and the integration links; the copy takes the browser time zone and starts on its save day, as each new task does; a copy keeps the prompt's
`/` picks), writes a
prompt (`/` picks a skill or an enabled integration as a tile; the task saves
the picks in `mentions`, and each run sends them with the prompt, see
[[skills]]), picks a
schedule (an interval, a daily or weekly time, or a cron expression), and
chooses which integrations the task may use. The list shows only the
integrations that are on for the user and connected, plus any integration the
task already uses (one that needs sign-in shows a Connect button and keeps its
switch, so the owner can take it off the task). Below the list, **Connect one**
opens the connect modal in the form, and **Browse all in Customize** opens
Customize → Integrations. New tasks start with each
listed integration on, each action inherited. For each enabled integration the
user sets Allow, Ask or Blocked per action, or for all actions at once
(`sections/scheduledTasks/TaskAppActionsModal.tsx`, in Read and Write groups
when the integration marks read-only actions; Customize lists the actions in
the shared actions table with its type filter instead), or resets them to the integration settings, within the
limits the admin set. While the prompt holds bracketed placeholders
(`lib/scheduledTasks/templates.ts:promptPlaceholders`, such as `[your industry]` in a suggestion), the form names them
under the prompt; a save does not ask, and the server does not check them. "Run once"
fires the task at once, even when it is paused. Its toast has View run
(`useStartScheduledRun` in `lib/scheduledTasks/hooks.ts`), which opens the run's chat,
or the run history while the worker has not made the chat yet, through the unsaved changes
guard. A 409 (a run is queued or running) shows a warning. A request with no answer, or a gateway
error (502, 503, 504), says that the run is not confirmed and points to the run history. The edit form has Save and run now
too: it saves, then starts a run the same way. A row on the Automations page
shows the status of a queued, running or parked last run. Pause or Resume in the task
actions menu or the list row menu stops and starts the fires; Resume schedules the next fire from the time of resume, so missed fires
do not run. A task whose rule has no more fires (`COUNT`, `UNTIL`) becomes
COMPLETED, after its last fire or on a resume after it: it keeps its runs and stays in the list, and it cannot be resumed
or rescheduled. Delete hides the task but keeps its runs. It cancels the
task's QUEUED runs, and stops each run in flight
(`scheduled_tasks/cancel.py:stop_runs_of_deleted_task__no_commit`, also the
work that an approval resumed); a run that has no chat response yet, or whose
Connect follow-up turn has not started, runs to its end. Pause cancels the
QUEUED and parked runs of fires (`SCHEDULED`), also a run whose response parked
before its status followed; a running response, and a Run once run, go on. A
repeated Pause cancels again. The executor does not start a run of a deleted
task, nor a fire of a paused task. The hourly stuck-run sweep cancels a parked
run of a deleted task, and a parked fire of a paused task, that the delete or
the pause missed
(`scheduled_tasks/cancel.py:cancel_parked_runs_of_stopped_tasks__no_commit`).

The form has **Artifact**
(`web/src/sections/scheduledTasks/TaskPagePicker.tsx`): a select of the
published artifacts that the user can edit, their own and those that another user
shares with them as editor (`GET /chat/pages`, which gives each page's owner
and the user's role, read in batches of 100 until it
has all of them,
`web/src/lib/hostedPages/hooks.ts:useEditableHostedPages`) with **None**, which a
new task starts with. A page of another user names its owner. It shows while published artifacts are on, and for a task that
names a page, so that its owner can take the page off while they are off. A
save sends `page_id` only when the user changed the page; null removes it.
Duplicate copies a page that is still there. A new task sends no page while
published artifacts are off, when the form has no field for it. A task that names a page shows
the result of its last refresh where a task shows its last run
(`sections/scheduledTasks/StatusBadges.tsx`): **Artifact updated** for a
succeeded run that published a version (`published_page_version`) or wrote
the page's saved data (`page_data_revision`), Awaiting
approval, and Failed, whose run history detail says that the run did not
update the page (`page_not_updated`). A task whose page is gone
(`lib/scheduledTasks/utils.ts:isTaskPageGone`, from `page.available` of the
task views) shows **Paused: artifact is gone** on its row and on its page, with
no next run, also in the seconds before the dispatcher pauses it. A
completed task stays **Completed** (`isPausedForGonePage`). Run once,
and Resume of a paused task, are off for it, with the reason as their
tooltip; Pause and Edit stay. The Overview tab links to the page.

Each fire adds a row to the task's run history. A run opens at
`/app?chatId=<chat_session_id>&scheduledTask=<task_id>`, with a banner that
names the task and the trigger of the run (scheduled or manual, from its
`trigger_source`; Run once and Save and run now are manual). A run's chat always shows in the Automations window, with the
task's sidebar row selected while the task exists
(`lib/sidebar/hooks.ts:useScheduledRunTaskId`). The
run history and the notification link name the task in `scheduledTask`, so the
window switches at once; a link without it (a reload, a copied link) switches
when the banner's run lookup returns. A running
run streams in the normal chat view. Scheduled chats are not in the chat
history list or chat search. After a run ends, the user can send follow-ups
in the same chat; those turns keep the task's integration settings.

A run's chat never uses the owner's Chrome, whatever the default browser
(`backend/onyx/chat/process_message.py`). The run's chat saves the Auto
approval mode in its tool options (`backend/onyx/scheduled_tasks/executor.py`),
so the Auto Approve Model decides each Ask call first; a task has no approval
mode setting. When a run reaches an Ask action that the model does not
approve, the turn parks, the run shows "Awaiting
approval", and the owner gets a notification. The owner approves in the chat
and the turn continues. A run that nobody approves is cancelled at the next
fire (which then runs) or 24 hours after its last approval request. The
approval notification is dismissed when the run stops waiting. Reject skips the action and the
turn finishes. A Stop in the chat cancels a running run, not a parked one.

A blue dot marks runs the owner has not opened: on each run, on each task row
in the sidebar (not on the list page cards), and on the Scheduled tab of the rail, which polls
`GET /scheduled-tasks/unviewed-count` every 30 seconds. It counts unopened
runs of every task the user owns
(`db/scheduled_task.py:unread_run_counts_for_user` has no kind filter). Opening the run's chat
marks the run viewed. "Mark all viewed" marks every run of the task.

A failed run sends an INFO notification. A dropped run (FAILED with
`no_worker` or `worker_stopped`; older rows `stuck`) sends none: the run
history shows a Dropped badge and the reason (`web/src/sections/scheduledTasks/StatusBadges.tsx:RunStatusBadge`).
A fire that overlaps a run that still
runs is recorded as skipped. There are no automatic retries. When the last 5
non-skipped runs of an active task failed, `mark_run_status` pauses the task and
notifies the owner (`_pause_after_failures__no_commit`; no Celery task). A
task that another transaction holds then is not paused; the next failure
checks again. Runs
that failed with `no_worker`, `worker_stopped` or `stuck` (a worker outage is
not the task's fault), or with `rate_limited` or `provider_unavailable` (the
response failed with a passing provider error: `llm_error.error_code`
`RATE_LIMIT` or `SERVICE_UNAVAILABLE`) do not count (`_PASSING_ERROR_CLASSES`),
and their failure does not start the check.

A run starts without a check of its integrations. Its chat has the connector
directory functions, so when it needs an integration of the task that it
cannot use (the owner must sign in, only an admin can fix the sign-in, or an
admin turned it off or made it not available), the agent shows a connect card
in the run's chat and finishes without it. A response that ends while a
needed app (not a proactive one) is not connected (its latest card that no
new offer superseded is open or answered Not now,
`db/chat_connections.py:unmet_needs`, and its sign-in does not work for the
owner, `integrations/call_credentials.py:signed_in`) fails the run
(`ScheduledTaskErrorClass.NEEDS_INTEGRATION`, its `error_detail` is only the
app names; the run history and the chat tool build the sentence). The run
records those integrations (`ScheduledTaskRun.missing_integration_ids`); later
cards, Not now answers and the owner's messages do not change the record or
the status. The owner gets one "needs an integration" notification; the next
fires run as usual. The card stays open in the chat's requests dock after the
run. A Connect answer in the chat moves the run back to RUNNING once each
recorded integration works for the owner (`signed_in`,
`resume_needs_integration_run__no_commit`, refused with a 400 while another
run of the task is queued, running or awaiting approval, under the task row
lock as run-now), clears the record, and starts the hidden follow-up turn of
the chat. A run of an earlier version has no record and resumes on any
Connect answer; the run's response is then that follow-up's
(`db/scheduled_task.py:get_run_response`: the prompt's response, or a later
response to a hidden `AGENT_RESULTS` question), and the sync follows it. A
suspended response with no request that waits for the owner is resuming after
an answer, so for `ANSWER_RESUME_GRACE` (2 minutes) after the last answer the
sync keeps the run status; after that it parks the run, so a continuation that
never started (over the usage limit) still ends at the next fire or expiry.
Older rows can hold the retired
`INTEGRATION_WAIT_TIMEOUT` error class and `NEEDS_SIGN_IN` skip reason. A run never calls an integration it does not need, so an unused
disconnected integration does not stop it. A deleted integration does not
stop the run: the run goes on without it. Only the task form shows the
integrations of the task that do not work (`ScheduledTaskDetail.integration_problems`).
A deleted one stays
as a row that the owner removes from the task. The task form's **Connect one** opens a modal that turns on or
signs in to an integration and adds it to the task without leaving the form.

Runs from before the move to chat have no chat and do not open.

The chat agent can also manage the user's tasks with tools, when the user asks
in a chat (**Build with <app name>**, with the app logo, in the New menu
(`web/src/sections/scheduledTasks/ScheduledTasksHeader.tsx`) of the Automations page and under the prompt of the new-task form opens a
new chat with a create request in its composer, not sent, through
`lib/scheduledTasks/paths.ts:handOffScheduledTaskToChat` (the text goes
through session storage, `lib/chat/promptHandoff.ts`, not the URL); from the form it
carries the typed prompt, and warns before leaving only for other edits. The
models already ask what the request leaves open and write a run prompt that
stands alone, so the create descriptions add no steps for it; `CronCreate` takes an
optional `until` date or `count`, which `schedule.cron_schedule_rrule` turns
into one `UNTIL` on each line, since a cron can give two lines); the operations depend on the model's tool family (Claude models
create, list and delete; other models create, find, change and run). Creating a task and turning a
paused task back on each wait for the user's approval in the chat; the card
shows the task as it will run: its prompt, its schedule and time zone, and the
integrations and skills that its runs get. The user approves each one: the
card offers no approval for the whole chat. A new task gets each available
integration and the time zone of its tool call (`default_timezone` or a
DTSTART `TZID`), else the time zone that the chat sends (the client's; UTC
when absent). The card of a tool call whose result has tasks names each task,
its schedule and next run, and links to the task page.

---

## Scope

This component owns:
- the task API, the task operations and schedule compilation;
- the agent tools that manage tasks, and their approval card payload;
- the dispatcher, the sweeper and the executor;
- task and run storage, and the run history;
- the task pages in `/app` and the run banner.

Neighbours:
- [[core-chat-loop]]: `run_chat_turn`, the headless turn the executor runs.
- [[mcp-and-custom-tools]]: durable approvals, which park and resume a run.
- [[chat-persistence]]: `ChatMessage.response_status`, the run's source of
  truth.
- [[sandbox-egress-proxy]]: the policy function that task settings feed.
- [[background-jobs]]: the shared Beat and queue machinery.

---

## Architecture

```
Beat (per tenant, every 30 s, primary queue)
  dispatch_due_scheduled_tasks
    _sync_chat_runs: interrupt ownerless responses, then
                     sync_chat_run__no_commit for each in-flight chat run
    pause_tasks_whose_page_is_gone__no_commit   (see Published artifact)
    claim_due_scheduled_tasks            FOR UPDATE SKIP LOCKED
    per task: names a page, published artifacts off -> SKIPPED (hosted_pages_off)
              cancel runs AWAITING_APPROVAL (superseded_by_next_fire)
              run QUEUED or RUNNING     -> SKIPPED (prior_in_flight)
              else                      -> QUEUED run row
              always advance next_run_at (rule fire + per-task offset;
                no next fire -> task COMPLETED)
    commit, send run_scheduled_task(run_id), fire time (old next_run_at) in a header

run_scheduled_task -> onyx/scheduled_tasks/executor.py:run_scheduled_task_logic
  1 lock the task, then the run; the run must still be QUEUED (Celery may
    redeliver); a deleted task, or a paused task for a fire -> CANCELLED
    owner must be active, hold WRITE_CHAT and be in budget, as a chat send;
    an owner who cannot chat -> FAILED (owner_cannot_chat), an ACTIVE task
    PAUSED (a COMPLETED task stays COMPLETED),
    one notification
    a task that names a page: published artifacts off -> SKIPPED
    (hosted_pages_off); its page gone -> CANCELLED (page_gone), an ACTIVE
    task PAUSED
  2 create the chat (default agent, Auto approval mode), link
    run.chat_session_id, copy the task's page to run.page_id, RUNNING:
    one commit, under the run's row lock
  3 run_chat_turn(prompt, approval_mode=INTERACTIVE)  completes or parks
  4 sync_chat_run__no_commit: the response status gives the run status
  any exception -> FAILED + notification; executor.py:_error_class maps
    OnyxError codes to error classes, and only an OnyxError detail is kept
    (other errors keep no error_detail). ScheduledRunHistory.tsx:runDetail
    gives each error class and skip reason a sentence with a next step that
    depends on whether the run has a chat; an unknown class gets a generic
    sentence, never its code

Approval in the chat -> the turn resumes on an API server; the next dispatch
tick moves the run to RUNNING and then to its end status.

Beat (per tenant, hourly, primary queue)
  cleanup_stuck_scheduled_runs  QUEUED too long -> FAILED (no_worker)
                                AWAITING_APPROVAL, no approval request in
                                24 h -> CANCELLED (approval_timeout)
                                AWAITING_APPROVAL of a deleted task, or a
                                fire of a paused task -> CANCELLED
                                (user_cancelled)
```

**Run status.** `db/scheduled_task.py:sync_chat_run__no_commit` maps the
status of the run's first chat response (`get_run_response`):
running → RUNNING, suspended → AWAITING_APPROVAL (FAILED with
`needs_integration` when it waits at a connect card), complete →
SUCCEEDED with a summary, limit (the agent used all its steps and wanted to
go on) → SUCCEEDED with a summary and `error_class` `step_limit`, which the
run history shows as a "Stopped early" warning badge, cancelled → CANCELLED,
error → FAILED. A complete or limit response of a run with a page is
FAILED with `page_not_updated` unless the run published the page or wrote
its saved data (see Published artifact). It notifies
on FAILED and AWAITING_APPROVAL. It converges, so the executor and every
dispatch tick can call it.

**Published artifact.** A task can name one published artifact that its runs refresh
(`scheduled_task.page_id`, the page's artifact ID). The column has no foreign
key: the ID stays when the page is gone, and that is what pauses the task. A
create or a patch sets it with `page_id`; a patch changes it only when its
body has the field, and null removes it. A save that gives a task a page
refuses a page that the task's owner cannot edit
(`operations._require_editable_page`). Who can edit a page is one function,
`backend/onyx/db/hosted_page.py:user_can_edit_hosted_page`: the user whose role on the
page is OWNER or EDITOR ([[hosted-pages]]), and nobody while
published artifacts are off. So an editor's automation refreshes a page of another
user, and it pauses when the share ends. The pages that keep a task from the
pause are `backend/onyx/db/hosted_page.py:select_pages_kept_by_automations`: the editable
pages, with each group share as its row has it, whatever the tier, and
without a read of the setting. A tier that reads Community for a time
therefore pauses no task. A run of such a task does not start: it fails
with `page_not_updated` (`executor._start_run`), and a run that is under way
publishes nothing.
A page is gone when that select does not have it
(`db/scheduled_task.py:page_is_gone`).

A run keeps the page that its task named when the run started
(`scheduled_task_run.page_id`, set by `executor._start_run`). A run with a
page is a page run for its whole life, and a run that started before its
task got a page is not one. The chat of a page run gets the `publish_page`
tool (`tools/tool_implementations/sandbox/page_tools.py:PublishPageTool`) in
place of `host_page`, with `copy_page` (`CopyPageTool`) to read the page's newest version, when the turn has the sandbox tools and published artifacts
are on (`chat/process_message.py`, `ChatTurnSetup.publish_page`), also in a
later turn that the owner sends in that chat. The tool takes no page. Each
call reads the run's page and whether the task still names it
(`db/scheduled_task.py:get_page_of_run_chat`), and refuses when the task
names another page or none. It then publishes a file of the VM as the next
version of the run's page
(`tools/tool_implementations/sandbox/artifact_operations.py:publish_page`,
with the page size limit), and records the version on the run
(`ScheduledTaskRun.published_page_version`,
`record_page_publish__no_commit`, only while the run is in flight, so a
later turn in the chat of a run that ended changes nothing on it). The record is a second transaction,
because the shared save of a version commits (`db/chat.py:save_chat_artifact`).
Each call must name the version that its file was built from
(`expected_current_version`), and a page with a newer version refuses it, so
a run never replaces a version that someone published meanwhile. The
executor names the run's page, its library file and its version to the agent
in the turn's additional context (`executor._page_context`,
`backend/onyx/prompts/page_tools.py`), which a resumed response keeps. The
artifact skill has the steps.

The chat of a page run also has the saved data tools
(`tools/tool_implementations/sandbox/page_data_tools.py`,
`build_page_data_tools`). In that chat they take the run's page only, and
refuse once the task names another page or none. A write records its revision
on the run (`ScheduledTaskRun.page_data_revision`,
`record_page_data_write__no_commit`) in the transaction of the write, while
the run is RUNNING or AWAITING_APPROVAL. A write in a later turn that the
owner sends in the chat of a run that ended lands and records nothing. A
read records nothing.

A page run is SUCCEEDED only with a recorded version or a recorded saved
data write (`sync_chat_run__no_commit`). A response that waits
for an approval is AWAITING_APPROVAL, and one that needs an integration fails
as `needs_integration`, as for each task.

A task pauses when its page is gone. Each dispatch tick pauses those tasks
before the claim (`pause_tasks_whose_page_is_gone__no_commit`), so no path
that removes a page has a hook: a stop of the hosting, a delete of the file
or of its chat, the retention task and an admin's delete all end the same
way. One statement finds the tasks and locks their rows (`FOR NO KEY UPDATE
SKIP LOCKED`), so a save that changes a task's page comes first or the task
waits for the next tick. The pause cancels the QUEUED runs (`page_gone`) and
sends one `SCHEDULED_TASK_PAUSED` notification
(`pause_for_gone_page__no_commit`). `executor._start_run` checks again, for a
page that goes after the tick or after a Run once. `run_task_now` and a
resume answer INVALID_INPUT while the page is gone
(`operations._require_runnable_page`). A page that comes back does not resume
the task; its owner does.

While published artifacts are off, a task that names a page starts no run and stays
as it is: the dispatcher records its fire as SKIPPED (`hosted_pages_off`) and
advances `next_run_at`, the executor skips a run that waited in the queue,
and the sweep pauses nothing. `run_task_now` and a resume answer
FEATURE_DISABLED, and a save refuses to give a task a page. The task fires
again at its next time after the setting is on. Each of those paths reads
`load_hosted_pages_enabled` itself.

The task views give `page` (`scheduled_tasks/models.py:TaskPage`), read at
each request in one query for all tasks of the list
(`operations._task_pages`), so a client knows that the page is gone before
the next tick pauses the task. `available` does not follow the setting.

**Schedules.** A task stores an RFC 5545 rule (`scheduled_task.rrule`: a
`DTSTART` line with a local time and no `TZID`, then `RRULE` lines that form
one set) and an IANA `timezone`. `scheduled_tasks/schedule.py`
owns the format: `compile_to_rrule` compiles the editor modes in the time
zone that the request sends (the browser's; when absent, UTC on create and
the stored zone of the task on a schedule patch), `cron_to_rrule`
converts cron input (a cron that restricts both day fields, with no ordinal
weekday, gives two lines),
`rrule_to_cron` gives the `cron_expression` of the API for a rule that came
from cron, and `describe_rrule` gives `human_readable_schedule`.
`validate_rrule` is the one check at save: it rejects a rule that is not
supported or has no fire in the window, rejects a COUNT whose fires do not
fit in the window, rejects a rule with two fires closer than
`SCHEDULED_TASK_MIN_INTERVAL_MINUTES` (default 60, at most 1440; 0 or a value
that is not an integer turns it off). `_min_gap_minutes` reads the rule shape
of each line (FREQ, INTERVAL, BYHOUR, BYMINUTE, and the wrap to the next hour
and to the next day when the day filters (BYMONTH, BYMONTHDAY, BYDAY) let two
consecutive dates fire). For a MINUTELY or HOURLY line it lists the minutes of day that the
INTERVAL grid from DTSTART reaches over one grid period (at most 1440 fires)
and takes the smallest gap. With day filters it counts only the grid days
that a matching date can fall on: it checks the dates of one 400-year
calendar cycle and maps each to its grid day modulo the GCD of the two
periods. A line with COUNT or UNTIL that finds a close pair
this way is checked again on its real fires when it has at most 1000. Other
lines do not scan calendar fires. So a
close pair from two lines (a cron with both day fields) or from a clock change
can pass. It stores COUNT as the UTC
instant (`UNTIL=...Z`) of its last fire. A saved rule is checked again only when its
schedule changes, so a faster task saved before the limit keeps running.
Evaluation (`next_fires`) looks `_HORIZON` ahead and checks days itself, so
its cost does not grow with the age of the rule; a rule with no fire in that
window is treated as a rule with no future fire. A pure interval (MINUTELY or HOURLY with no BY
part) counts elapsed time from the instant of DTSTART; other rules run on the
local wall clock of the task zone, as cron does. The due-task query reads only
`next_run_at`. The column holds the dispatch time (the fire plus the task
offset); `dispatch_fire` gives the fire, which the API returns as
`next_run_at` and which the user sees. `decode_editor_state` gives the editor mode and payload of a
rule (`editor_state` in the API): the interval and daily/weekly modes from
the rule, with the stored `editor_mode` as the hint when one rule shape fits
both modes, and other cron-shaped rules as their cron in the advanced mode. The
web editor and the task pages use it; a rule with no editor state, and the
rule of a COMPLETED task, show read-only. A save sends the schedule and
the browser zone only when the user changed the schedule. The form posts
each schedule that it can show, also an unchanged one (debounced,
`lib/scheduledTasks/hooks.ts:useSchedulePreview`, called in `TaskForm`) to
`POST /scheduled-tasks/schedule-preview` (`operations.preview_schedule`:
`compile_to_rrule`, `validate_rrule`, `describe_rrule`, `next_fires` as of
now), which gives the description and next runs, or the reason that a save
refuses the schedule as `error` with status 200. `ScheduleEditor` shows the
runs, or the error in their place, and the form does not save while the
check of the current schedule gives an error. The preview takes the later
runs from its first run, as the saved detail does. An unchanged schedule of
a saved task shows the stored `next_runs` instead, and the error of its
check, so a task saved under a longer minimum interval opens and does not
save until the user changes the schedule. The form does not check an
unchanged cron longer than the create limit (256 characters), which a saved
rule can decode to; a save does not send it. The preview also gives
`min_interval_minutes`; the form keeps the last value and `ScheduleEditor`
does not offer a shorter interval: Custom interval hides Minutes while the
minimum is one hour or more (unless the task counts in minutes), starts at
the minimum, and names it under the fields; Every hour hides when the
minimum is longer; `lib/scheduledTasks/schedule.ts:scheduleError` refuses a
shorter interval before the server check. A cron that croniter refuses gives
a message that names the field (`schedule._cron_field_problem`). A new task
starts on weekdays at 09:00.

**Routes.** One router, `server/features/scheduled_tasks/api.py`, is
mounted at `/scheduled-tasks`. It compiles the editor payload to a rule and
calls `scheduled_tasks/operations.py` (create, list, get, update, delete, run
now), which the agent tools call too; each operation commits its own change
and raises `OnyxError`. The editor shows a refused save in the form until the
next edit.
`POST /scheduled-tasks/schedule-preview` checks an unsaved editor schedule
(see the editor above). `GET /scheduled-tasks/action-policies` is the new-task catalog (each
integration enabled); a create with no `integrations` saves a link for each
catalog integration, and
`GET /scheduled-tasks/chat-sessions/{id}/run` feeds the banner (null for a
normal chat).

**Integrations.** Task create and patch accept
`integrations: [{integration_id, action_settings}]`, with the same
`action_settings` shape as an agent link (actions and argument overrides by
action id), checked and stored by
`integrations/craft.py:replace_task_integrations__no_commit` as the link's
`default_policy` and `scheduled_task__integration_action` rows
(`db/integration_policy.py:replace_task_integration_links__no_commit` refuses
an id that is not an action of its integration). A run's chat reads them
through `db/integration_policy.py:list_chat_task_link_settings`. In the chat of
a run, `integrations/policy.py:chat_integrations` gives the chat the task's
integrations with the task's settings, also those the owner turned off, and
also after the run ends, so a VM command that outlives the run never gains
the agent's integrations. Tool construction, the approval check and the
sandbox proxy all read it. The
catalog (`list_task_integration_views`) lists what chat can run
(`integrations/craft.py:_has_chat_tools`): MCP, OpenAPI and GraphQL
integrations. It leaves out an integration whose connection state for the user is
not `connected`, unless the task already links it, so a new task, from the
editor or from an agent tool, never gets an integration that it cannot call.
`integrations/craft.py:task_integration_problems` gives, for each task, the
linked integrations that a run cannot use now (`TaskIntegrationProblemKind`):
only the task detail returns them, as `integration_problems`, for the editor.
Runs do not read them; a run fails at the call instead.
Deleting an integration (`integrations/service.py`) first writes a
`scheduled_task__removed_integration` row for each live task that links it
and notifies each owner, because the link rows go with the integration. The
row is the task's record of the loss until the owner selects **Remove from
task** (`DELETE /scheduled-tasks/{id}/removed-integrations/{removed_id}`);
reading the notification does not clear it. The table has no foreign key and
the hook locks no task row, so a delete cannot deadlock with a task save.

**Agent tools.** `tools/tool_implementations/scheduled_tasks/` gives the
root chat agent one tool per operation in the shape of its tool family
(`SCHEDULE_SHAPES`; [[tools-framework]] "Tool shapes"): `CronCreate`,
`CronList`, `CronDelete` for Claude models, and `automations_create`,
`automations_update`, `automations_peek`, `automations_run_now` for the
others. In code mode each is a DEFERRED function of the `scheduled_tasks`
group, called by its tool name. Cron input converts with `schedule.cron_schedule_rrule` (not
recurring: `COUNT=1` at the first match after the model's call); RRULE or
VEVENT text with `schedule.calendar_schedule_rrule` (a `TZID` on `DTSTART`
sets the zone, no `DTSTART` starts when the card is made). The approval card
carries the compiled `rrule`; after the approval, the create saves the task
of the card, with its rule and only its integrations (`db/approval_request.py:approved_request`: the request
that `ToolInvocation.approval_id` names, approved for the action; the runtime
and code mode cells set the ID for a direct call and a program's call). A one-time task
whose time has passed then creates nothing, and `schedule.validate_rrule`
asks for a new time. The zone is the call's, else the chat's
(`SendMessageRequest.timezone`, kept in `ChatFeatureState.timezone` so a
resumed response keeps it, and handed by an ending turn to the queued turn
that it starts: `dispatch_pending_chat_messages(timezone=)`), else UTC; a
queued turn that another process starts uses UTC. The system prompt's date
uses the same zone. The create tools carry `SCHEDULED_TASK_CREATE_APPROVAL`
(`onyx:scheduled_tasks.create`, in
`integrations/models.py:ALWAYS_ASK_BUILTIN_ACTIONS`, so it always asks); their
`approval_details` gives `operations.create_approval`, the typed
`scheduled_task_create` payload that `approval_request.arguments` stores.
`automations_update` carries `SCHEDULED_TASK_RESUME_APPROVAL`
(`onyx:scheduled_tasks.resume`, also always asks): a call that turns a paused
task on waits for `operations.resume_approval`, the `scheduled_task_resume`
payload (the task as the update leaves it, its own integrations, and
`task_id`, with no next run for a task whose schedule ended: the resume then
completes it); other updates run. Under the task row lock, a resume of a
paused task runs only with an approved card whose `task_updated_at` (the
version of the task that the card read) equals the task's `updated_at`, which
a change of the integrations sets too; a new schedule saves the card's rule.
A list result gives the newest `LIST_MAX_TASKS` tasks, each prompt shortened
to `LIST_PROMPT_MAX_CHARS`. As for each action that always asks, only a turn with a person to
ask (`ApprovalMode.INTERACTIVE`) gets the create and update tools; a turn
with no approver or an eval run (`RUN_WITHOUT_ASKING`) gets only the tools
that never ask. `ChatFeature` adds the tools to the root only, before code
mode wraps its tools, and saves that it has them
(`ChatFeatureState.schedule_tools`) so a restored root gets them again; the
turn's `adopt_root` (`chat/execution.py`) records the actions of the root's
own tools and the functions of its programs in its run store
(`ChatRunStore.add_tool_identities`), new or restored. The chat of a
scheduled run (`get_run_of_chat_session`, read in `prepare_chat_turn`) and an
anonymous user get no tools, so a run makes no tasks. `operations.update_task`
compiles a new schedule (an editor payload, or calendar text from a tool) in
the request's zone, else the task's, with one locked read of the task. The
operations give `next_run_at` as the fire of the next run
(`schedule.dispatch_fire` of the stored dispatch time), for a paused task the
next fire after now, and none for a COMPLETED task; the API and the tool
results read it. The web
timeline finds the calls by name and by their built-in start packet (no tool
id) (`web/src/lib/timeline/chat/renderers/scheduledTasks/`) and refreshes the
task list after a change. The web, mobile and widget clients send the
timezone, and the desktop app's window is the web client; the CLI and the
desktop launcher's Ask send none (UTC).

---

## Contracts and traps

1. `advance-in-claim-txn` **Advance `next_run_at` in the claiming
   transaction.** `claim_due_scheduled_tasks` holds `FOR UPDATE SKIP LOCKED`
   row locks until commit. Advancing later, or claiming without the lock,
   double-fires a tick across replicas.
2. `enqueue-after-commit` **Enqueue only after commit.**
   The executor must not see a run row that rolls back. If the process dies
   between commit and send, the run stays `QUEUED` and the sweeper fails it.
3. `send-expires-and-tenant` **Every send needs `expires=` and `tenant_id`.**
   The dispatcher and Run once both send through
   `scheduled_tasks/enqueue.py:send_scheduled_run`, which expires after
   `SCHEDULED_RUN_QUEUE_RESIDENCY_SECONDS` (3 h), which is also the
   age at which `cleanup_stuck_scheduled_runs` drops it (`no_worker`). While a run is
   QUEUED, `started_at` is its queue clock. `_start_run` sets it to the real
   start, and `_sync_chat_runs` drops a started run with no chat response
   after `NO_RESPONSE_OLDER_THAN` (15 min, `worker_stopped`).
4. `link-session-before-turn` **The response is the run's source of truth.**
   Write run status only through `sync_chat_run__no_commit` or a cancel.
   The turn can end on any API server after an approval, so nothing at the
   end of the executor alone may decide the status.
5. `task-choices-default-ask` **A run chat keeps the task's authority.**
   `chat_integrations` uses the task's current links in the chat of a run,
   also after the run ends, so a command that outlives the run never gains
   the agent's integrations. This holds for each agent that the chat calls
   or names too; an action that such an agent's own link blocks stays
   Blocked (`integrations/policy.py:_with_agent_blocks`). A task edit applies to that chat too. Saved
   user choices (Allow, Ask, Blocked) do not apply to a task link
   (`AgentIntegration.task_link`). The task's settings are link settings: an
   admin Blocked stays final
   (`integrations/policy.py:resolve_action_policies`).
6. `run-link-hides-chat` **The run link is what hides a scheduled chat.**
   History (`get_chat_sessions_by_user`), search and delete-all apply
   `db/chat.py:not_a_scheduled_run_chat`. The executor creates the chat and
   links it in one commit, so a run chat is never listed. The link has no
   foreign key, because adding one would lock `chat_session`; the dispatcher
   cancels a run whose chat was hard-deleted (`chat_deleted`) and clears its
   chat id.
7. `executor-never-reraises` **Do not re-raise from the executor.** A Celery
   retry would run the prompt and its side effects twice.
8. `failure-paths-notify` **New failure paths must notify.** Use
   `notify_run_owner__no_commit`. Dropped runs (`no_worker`,
   `worker_stopped`) stay silent and show only in the run history.
9. `dispatch-on-primary` **Keep the dispatcher and sweeper on the primary
   queue.** Long executor runs on `scheduled_tasks` would stall dispatch.
10. `cancel-before-fire` **A fire cancels a parked run, not a running one.**
    Only AWAITING_APPROVAL runs are cancelled; a RUNNING or QUEUED run makes
    the fire SKIPPED and is not sent again. A redelivered message is safe:
    `_start_run` starts only a QUEUED run, under its row lock. "Run once"
    cancels nothing and returns 409 while a run is QUEUED or RUNNING. An approval can resume the
    response before the run status follows, so cancel only through
    `chat/run_store.py:cancel_parked_response`, which leaves an owned
    response alone; `stop_response` would stop the approved work. A pause
    cancels parked fires the same way. Only a delete uses `stop_response`,
    because it must stop all work of the task.
11. `run-viewed-revision` **Run read state mirrors Outputs artifacts.**
    `mark_run_status` increments `version` when a run moves into a status
    with results (`has_results()`: terminal or AWAITING_APPROVAL). SKIPPED
    rows stay at version 0. `viewed_revision` only moves forward. A run is
    unviewed while `(viewed_revision ?? 0) < version`.
12. `task-lock-first` **Lock the task row before a run row.** A fire, a
    pause, a delete and `executor._start_run` (`lock_task_of_run`) lock the
    task first, so a pause or a delete and the start of a run serialize: the
    pause cancels the QUEUED run, or the start sees the paused task. A path
    that holds a run row and then pauses the task (the fifth failure in a
    row) uses `pause_scheduled_task__no_commit`, which skips a task that
    another transaction holds, so the two lock orders cannot deadlock. A
    task lock is `FOR NO KEY UPDATE`: the foreign key check of a run update
    does not wait for it. A Connect answer that resumes a failed run
    (`resume_needs_integration_run__no_commit`) locks the task first too.
13. `page-run-one-door` **A page run changes a published artifact only through
    `publish_page` and the saved data tools, and only its own page.** In the chat of such a run, the
    turn gets no `host_page` and no `publish_page_version` tool, and the tools over the
    user's files refuse to add a version to any published artifact
    (`tools/tool_implementations/sandbox/artifact_operations.py:_refuse_page_version_in_page_run`),
    so untrusted text that the run reads cannot make it replace another page
    while nobody watches. A new operation that adds a version to an artifact
    by its ID must go in that check. The success rule reads only the version
    that `publish_page` recorded and the revision that a saved data write
    recorded.

---

## Decisions

- **One run engine.** The dispatcher sends every task, old Craft tasks too,
  to the chat executor. Runs have no link to Craft build sessions, and Craft
  sessions have no scheduled-task authority. The migration that moved runs to
  chat failed the Craft runs that were still in flight.
- **Default agent only.** A task has no agent column yet.
- **The chat time cap.** A run has no cap of its own: it ends with its
  response, which stops itself at the chat deadline (`CHAT_EXECUTION_TIMEOUT_S`,
  one hour). The run then ends FAILED with `timeout`. A response whose worker
  died is interrupted through `interrupt_ownerless_responses`.
- **Skip, not queue, an overlapping fire.** A slow task cannot pile up runs.
- **No run retries.** A partly done run may have acted on external
  integrations. The LLM layer retries transient provider errors, rate limits
  too, before the first chunk (`LitellmLLM.stream_raw`). A usage limit and a
  provider outage do not count toward the pause.

---

## Known issues

- Each rule except a pure interval fires on the local wall clock, as cron does. In the
  hour that a daylight-saving change repeats, it fires only in the first
  instance; in the time that the change skips, a fire moves later by the size
  of the change.
- After an approval, the run status follows the resumed turn only at the next
  dispatch tick (up to 30 s late).

---

## Dependencies

- [[core-chat-loop]]: `run_chat_turn`.
- [[mcp-and-custom-tools]]: durable approvals and `stop_response`.
- [[sandbox-egress-proxy]]: policy precedence.
- [[background-jobs]]: Beat entries, queues and the worker set.
- [[notifications]]: `SCHEDULED_TASK_FAILED`, `SCHEDULED_TASK_AWAITING_APPROVAL`.
- [[multi-tenancy]]: per-tenant Beat fan-out and the `tenant_id` kwarg.

---

## Recipes

- `celery-task` **A Celery task for this feature.** Copy
  `cleanup_stuck_scheduled_runs` for short DB work or `run_scheduled_task`
  for work that runs a turn. Short DB work goes on `primary`
  ([[#dispatch-on-primary]]). Pass `expires=` and `tenant_id`.
- `run-status-or-error-class` **A run status or error class.** Add it to
  `ScheduledTaskRunStatus` or `ScheduledTaskErrorClass` in
  `backend/onyx/db/enums.py`, to `_RUN_STATUS_BY_RESPONSE_STATUS` if a
  response status maps to it, and to the web types and status badges
  (`web/src/sections/scheduledTasks/StatusBadges.tsx`).
- `investigate-task-did-not-run` **Investigate "my task did not run".** Read
  the task's run rows. A `SKIPPED` row names the reason. A `QUEUED` row that
  never starts means the `scheduled_tasks` worker is not running or the
  message expired. No row means the dispatcher did not claim the task: check
  `next_run_at` and the tenant's Beat.
- `run-metrics` **Run metrics and the run-end log.**
  `onyx/server/metrics/scheduled_task_metrics.py`. `mark_run_status` and
  `insert_run` call `record_run_end_after_commit` when a run first reaches a
  terminal status. The end is kept in the session with the transaction or
  savepoint that was open, and Session listeners record it only when the
  outermost transaction commits: a released savepoint passes its ends to its
  parent, and a rolled-back one drops only its own. It counts the run
  (status, error class, trigger), observes its duration when it started, and
  writes one `scheduled_task_run_end` log line with the task, run and tenant
  ids. Ids are never labels. A run that resumes after an integration reconnect
  ends again and is counted at each end, so the counts are approximate. `_start_run`
  observes the dispatch lag from the fire time (the old `next_run_at`, so the
  task's spread offset is not lag), which the dispatcher sends in the
  `FIRE_AT_HEADER` Celery message header (a header, so a worker of the
  previous release ignores it); a run without it (Run now) uses its queue
  time. Each dispatch tick samples the tenant's oldest QUEUED run for the
  `onyx_scheduled_task_oldest_queued_age_seconds` gauge.
- `investigate-silent-failure` **Investigate "my run failed and I got no
  notification".** A dropped run (`no_worker`, `worker_stopped`, older
  `stuck`) is silent by design; its run history row gives the reason. For other
  classes, search the logs for `Failed to create scheduled-task notification`.
- `setup-task-policy-test` **Set up a task-policy test.** Give the task one
  integration with an action on Ask. Run once: the run parks as
  AWAITING_APPROVAL. Approve in the chat: the run ends SUCCEEDED within one
  dispatch tick. A follow-up after the run keeps the task's settings.

---

## Verification

- Dispatch, run sync, next-fire cancel, approval timeout, task authority and
  the hidden history: `backend/tests/external_dependency_unit/scheduled_tasks/`.
- The API: `backend/tests/integration/tests/scheduled_tasks/test_scheduled_tasks_api.py`.
- The agent tools of both families, the approval and the root-only rule:
  `backend/tests/integration/tests/scheduled_tasks/test_scheduled_task_tools.py`;
  each shape's `request()`: `backend/tests/unit/onyx/tools/tool_implementations/scheduled_tasks/test_shapes.py`.
- Playwright: `web/tests/e2e/scheduled-tasks/` needs the `scheduled_tasks`
  Celery worker (the `full` ODS profile).
