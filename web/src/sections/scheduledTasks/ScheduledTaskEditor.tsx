"use client";

import { useCallback, useEffect, useId, useRef, useState } from "react";
import useSWR, { mutate } from "swr";
import { useDeadline } from "@opal/hooks";
import { useFormatter, useTranslations } from "next-intl";
import {
  Button,
  InputTypeIn,
  LinkButton,
  MessageCard,
  Text,
} from "@opal/components";
import { richNodes } from "@opal/utils";
import { InputVertical, Section, SettingsLayouts, toast } from "@opal/layouts";
import { useNavigation, useSearchParams } from "@opal/navigation";
import DetailSection from "@/sections/customize/DetailSection";
import ScheduleEditor from "@/sections/scheduledTasks/ScheduleEditor";
import TaskActionPolicies, {
  type RestoredIntegrations,
} from "@/sections/scheduledTasks/TaskActionPolicies";
import TaskPagePicker from "@/sections/scheduledTasks/TaskPagePicker";
import {
  minimumIntervalArgs,
  scheduleError,
} from "@/lib/scheduledTasks/schedule";
import type {
  EditorMode,
  EditorPayload,
  EditorState,
  TaskIntegrationLink,
} from "@/lib/scheduledTasks/taskTypes";
import { errorHandlingFetcher } from "@/lib/fetcher";
import {
  revalidateScheduledRunViews,
  useBrowserTimeZone,
  useSchedulePreview,
  useScheduledTaskFormat,
  useStartScheduledRun,
  useTasksCrumb,
} from "@/lib/scheduledTasks/hooks";
import {
  handOffScheduledTaskToChat,
  scheduledTaskHref,
} from "@/lib/scheduledTasks/paths";
import {
  createScheduledTask,
  updateScheduledTask,
} from "@/lib/scheduledTasks/svc";
import type { ScheduledTaskDetail } from "@/lib/scheduledTasks/types";
import {
  isScheduledTaskTemplateId,
  promptPlaceholders,
  SCHEDULED_TASK_TEMPLATES,
  templateIntegration,
  type TemplateIntegration,
  WEEKDAYS,
} from "@/lib/scheduledTasks/templates";
import { SWR_KEYS } from "@/lib/swr-keys";
import UnsavedChangesModal from "@/sections/modals/UnsavedChangesModal";
import PromptInput from "@/sections/input/PromptInput";
import { requestMentions } from "@/lib/chat/mentions";
import type { ComposedMention, Mention } from "@/lib/chat/types";
import useUnsavedChangesGuard from "@/hooks/useUnsavedChangesGuard";
import { clearDraft, draftKey, readDraft, writeDraft } from "@/hooks/useDraft";
import { useUser } from "@/providers/UserProvider";
import { useSettings } from "@/lib/settings/hooks";

// The limits of the scheduled-task API.
const NAME_MAX_CHARS = 200;
const PROMPT_MAX_CHARS = 20_000;

interface ScheduledTaskEditorProps {
  /** Absent for a new task. */
  taskId?: string;
}

/** Counts code points after trimming, as the server does. */
function charCount(text: string): number {
  return Array.from(text.trim()).length;
}

// A user who keeps the default schedule gets five runs a week, not one an hour.
const DEFAULT_SCHEDULE: { mode: EditorMode; payload: EditorPayload } = {
  mode: "daily_weekly",
  payload: { time_of_day: "09:00", weekdays: WEEKDAYS },
};

/** The form as a sign-in redirect left it, kept in session storage until
 * the sign-in returns to the editor. */
interface RedirectDraft {
  name: string;
  prompt: string;
  mentions?: ComposedMention[];
  mode: EditorMode;
  payload: EditorPayload;
  integrations: RestoredIntegrations;
  /** Absent in a draft that an earlier version kept. */
  pageId?: string | null;
}

interface TaskDraft {
  name: string;
  prompt: string;
  mentions?: Mention[];
  mode: EditorMode;
  payload: EditorPayload;
  /** The integrations of the task that the draft copies. */
  integrations?: TaskIntegrationLink[];
  /** The page of the task that the draft copies, when it is still there. */
  pageId?: string;
  /** The catalog integration that a suggestion uses. */
  integration?: TemplateIntegration;
}

// The cron limit of the create API. A saved rule can decode to a longer cron.
const CRON_MAX_CHARS = 256;

/** The schedule of a task as the editor shows it. A rule that the editor
 * cannot show copies as its cron form. With no cron form that a create
 * accepts, the copy starts with the default. */
function copiedSchedule(task: ScheduledTaskDetail): EditorState {
  const schedule: EditorState | null =
    task.editor_state ??
    (task.cron_expression
      ? { mode: "advanced", payload: { cron: task.cron_expression } }
      : null);
  if (
    !schedule ||
    ("cron" in schedule.payload &&
      schedule.payload.cron.length > CRON_MAX_CHARS)
  )
    return DEFAULT_SCHEDULE;
  return schedule;
}

/** The saved picks as the prompt field shows them. The backend keeps only
 * picks whose `/name` is in the prompt, so each has its name. */
function composedMentions(saved: ScheduledTaskDetail["mentions"]): Mention[] {
  return saved.map((mention) => ({ ...mention, name: mention.name ?? "" }));
}
/** What a save sends: where a tile sits is no change. */
const picksKey = (mentions: readonly ComposedMention[]) =>
  JSON.stringify(requestMentions(mentions));

// How long the form waits to ask again for a task whose pending run the
// dispatcher has not started yet.
const OVERDUE_RETRY_MS = 30_000;

export default function ScheduledTaskEditor({
  taskId,
}: ScheduledTaskEditorProps) {
  const t = useTranslations("scheduledTasks.editor");
  const tTemplates = useTranslations("scheduledTasks.templates");
  const tasksCrumb = useTasksCrumb();
  const searchParams = useSearchParams();
  const templateId = searchParams.get("template");
  // A new task can copy a task the user owns.
  const duplicateId = taskId ? null : searchParams.get("duplicate");
  const sourceId = taskId ?? duplicateId;
  // A copy takes one fresh read of the source: the cache can hold the task
  // from before a chat edit, and a later read must not change the form.
  const [copied, setCopied] = useState<{
    id: string;
    task: ScheduledTaskDetail;
  } | null>(null);
  // A copy has its own key, so a request of the task page for the same task
  // cannot take the place of its fresh read.
  const openingId = useId();
  const sourceUrl = sourceId ? SWR_KEYS.chatScheduledTask(sourceId) : null;
  const { data, error, isLoading } = useSWR<ScheduledTaskDetail>(
    sourceUrl && duplicateId ? [sourceUrl, openingId] : sourceUrl,
    (key: string | [string, string]) =>
      errorHandlingFetcher(typeof key === "string" ? key : key[0]),
    {
      revalidateOnFocus: false,
      ...(duplicateId && { dedupingInterval: 0 }),
      onSuccess: (task: ScheduledTaskDetail) => {
        if (!duplicateId) return;
        setCopied((current) =>
          current?.id === duplicateId ? current : { id: duplicateId, task }
        );
      },
    }
  );
  const source = copied?.id === duplicateId ? copied.task : undefined;
  let draft: TaskDraft | undefined;
  if (source) {
    const schedule = copiedSchedule(source);
    draft = {
      // The name is cut, not the marker, which can come after the name.
      name: t("copyName", {
        name: Array.from(source.name)
          .slice(
            0,
            NAME_MAX_CHARS - Array.from(t("copyName", { name: "" })).length
          )
          .join(""),
      }),
      prompt: source.prompt,
      mentions: composedMentions(source.mentions),
      mode: schedule.mode,
      payload: schedule.payload,
      integrations: source.integrations,
      pageId: source.page?.available ? source.page.artifact_id : undefined,
    };
  } else if (!sourceId && isScheduledTaskTemplateId(templateId)) {
    draft = {
      name: tTemplates(`${templateId}.title`),
      prompt: tTemplates(`${templateId}.prompt`),
      mode: "daily_weekly",
      payload: SCHEDULED_TASK_TEMPLATES[templateId].schedule,
      integration: templateIntegration(templateId),
    };
  }
  // The form reads its sign-in draft once, under the user's key, so it waits
  // for the user that a full-page sign-in return loads again.
  const userResolution = useUser().userResolution;
  if (
    (taskId && !data) ||
    (duplicateId && !source) ||
    userResolution !== "resolved"
  )
    return (
      <SettingsLayouts.Root
        width="lg"
        loading={
          isLoading ||
          (duplicateId !== null && !source && !error) ||
          userResolution === "loading"
        }
        error={
          error
            ? t("loadFailed")
            : userResolution === "unavailable"
              ? t("userLoadFailed")
              : false
        }
      >
        <SettingsLayouts.Header
          trail={[tasksCrumb]}
          title={taskId ? t("editTitle") : t("newTitle")}
        />
        <SettingsLayouts.Body />
      </SettingsLayouts.Root>
    );
  return (
    <TaskForm
      key={
        taskId ??
        (duplicateId ? `duplicate-${duplicateId}` : `new-${templateId ?? ""}`)
      }
      task={taskId ? data : undefined}
      draft={draft}
    />
  );
}

interface TaskFormProps {
  task: ScheduledTaskDetail | undefined;
  draft: TaskDraft | undefined;
}

function TaskForm({ task, draft }: TaskFormProps) {
  const t = useTranslations("scheduledTasks.editor");
  const tScheduleEditor = useTranslations("scheduledTasks.scheduleEditor");
  const tBuild = useTranslations("scheduledTasks.buildWithChat");
  const { appName, hosted_pages_enabled: hostedPages } = useSettings();
  const tasksCrumb = useTasksCrumb();
  const navigation = useNavigation();
  const startRun = useStartScheduledRun();
  const format = useFormatter();
  const timeFormat = useScheduledTaskFormat();
  // A new task, or a save that changes the schedule, takes the browser's time zone.
  const timeZone = useBrowserTimeZone();
  // Null: the editor cannot show the stored rule.
  const [decoded] = useState(() =>
    task
      ? task.editor_state
      : draft
        ? { mode: draft.mode, payload: draft.payload }
        : DEFAULT_SCHEDULE
  );
  // The saved rule as the form loaded it. While a fetch of the task brings
  // the same rule, its next runs show; a rule that another tab saved shows
  // in words instead.
  const [loaded] = useState(() =>
    task ? { rrule: task.rrule, timeZone: task.timezone } : null
  );
  const savedRuns =
    task && loaded
      ? task.rrule === loaded.rrule && task.timezone === loaded.timeZone
        ? task.next_runs
        : null
      : undefined;
  // The server knows when it starts the pending run, so the form fetches
  // the task again then. While the server still shows that time as pending,
  // it asks again after a short wait.
  const pending = task?.pending_dispatch_at ?? null;
  const [overdue, setOverdue] = useState<{
    pending: string;
    retryAt: number;
  }>();
  const taskId = task?.id;
  useDeadline(
    pending === null
      ? null
      : overdue?.pending === pending
        ? overdue.retryAt
        : Date.parse(pending),
    () => {
      if (!taskId || pending === null) return;
      void mutate(SWR_KEYS.chatScheduledTask(taskId)).then(() =>
        setOverdue({ pending, retryAt: Date.now() + OVERDUE_RETRY_MS })
      );
    }
  );
  // A completed task keeps its schedule.
  const scheduleReadOnly =
    task !== undefined && (decoded === null || task.status === "COMPLETED");
  const initial = decoded ?? DEFAULT_SCHEDULE;
  const { user } = useUser();
  // Keyed by user, so another account in this tab does not get the form.
  const redirectDraftKey = draftKey(
    "scheduledTask",
    `${user?.tenant_id ?? ""}:${user?.id ?? ""}:${task?.id ?? "new"}`
  );
  const [restored] = useState(() => readDraft<RedirectDraft>(redirectDraftKey));
  useEffect(() => clearDraft(redirectDraftKey), [redirectDraftKey]);
  const start =
    restored && !scheduleReadOnly
      ? { mode: restored.mode, payload: restored.payload }
      : initial;
  // The values a save would change, as the form mounted; a suggestion's
  // are not edits yet.
  const [baseName] = useState(() => task?.name ?? draft?.name ?? "");
  const [basePrompt] = useState(() => task?.prompt ?? draft?.prompt ?? "");
  const [basePageId] = useState(
    () => task?.page?.artifact_id ?? draft?.pageId ?? null
  );
  const [name, setName] = useState(restored?.name ?? baseName);
  const [prompt, setPrompt] = useState(restored?.prompt ?? basePrompt);
  const [pageId, setPageId] = useState(
    restored?.pageId === undefined ? basePageId : restored.pageId
  );
  // The skills and integrations picked with `/`; each run sends them.
  const [basePicks] = useState<ComposedMention[]>(
    () => (task ? composedMentions(task.mentions) : draft?.mentions) ?? []
  );
  const [mentions, setMentions] = useState(restored?.mentions ?? basePicks);
  const [mode, setMode] = useState<EditorMode>(start.mode);
  const [payload, setPayload] = useState<EditorPayload>(start.payload);
  const [integrations, setIntegrations] = useState<
    TaskIntegrationLink[] | null
  >(null);
  // The integrations as first loaded, to tell whether the user changed them.
  const [initialIntegrations, setInitialIntegrations] = useState<
    TaskIntegrationLink[] | null
  >(null);
  const [touched, setTouched] = useState({ name: false, prompt: false });
  const [saving, setSaving] = useState(false);
  // The server's reason for the last failed save. The user's next edit
  // clears it; a background update of the integrations does not.
  const [saveError, setSaveError] = useState<string | null>(null);
  // State updates land on the next render; the ref stops a second click
  // in the same frame from sending a second save.
  const savingRef = useRef(false);

  // The server's shortest time between two runs, from the last schedule
  // check; 0 until one returns.
  const [minIntervalMinutes, setMinIntervalMinutes] = useState(0);
  const scheduleProblem = scheduleReadOnly
    ? null
    : scheduleError(mode, payload, minIntervalMinutes);
  const nameError = !name.trim()
    ? t("errors.nameRequired")
    : charCount(name) > NAME_MAX_CHARS
      ? t("errors.tooLong", { max: NAME_MAX_CHARS })
      : null;
  const promptError = !prompt.trim()
    ? t("errors.promptRequired")
    : charCount(prompt) > PROMPT_MAX_CHARS &&
        prompt.trim() !== task?.prompt.trim()
      ? t("errors.tooLong", { max: PROMPT_MAX_CHARS })
      : null;
  // A save sends the schedule only when the user changed it, so other edits
  // keep the stored rule and its time zone.
  const scheduleChanged =
    !scheduleReadOnly &&
    (mode !== initial.mode ||
      JSON.stringify(payload) !== JSON.stringify(initial.payload));
  const scheduleTimeZone =
    loaded && !scheduleChanged ? loaded.timeZone : timeZone;
  // An unchanged schedule is checked too: a task saved before a longer
  // minimum interval must show why a save refuses it. A saved rule can
  // decode to a cron over the create limit; a save does not send it, so the
  // limit does not block other edits.
  const longSavedCron =
    !scheduleChanged &&
    "cron" in payload &&
    payload.cron.length > CRON_MAX_CHARS;
  const preview = useSchedulePreview(
    scheduleReadOnly || scheduleProblem || longSavedCron
      ? null
      : {
          editor_mode: mode,
          editor_payload: payload,
          timezone: scheduleTimeZone,
        }
  );
  if (preview !== null && preview.min_interval_minutes !== minIntervalMinutes) {
    setMinIntervalMinutes(preview.min_interval_minutes);
  }
  // A draft restored after a sign-in holds edits that no save has kept,
  // whatever they changed.
  // The edits that the chat entry loses: the chat gets only the prompt.
  const editsBesidesPrompt =
    restored !== null ||
    name !== baseName ||
    scheduleChanged ||
    pageId !== basePageId ||
    picksKey(mentions) !== picksKey(basePicks) ||
    JSON.stringify(integrations) !== JSON.stringify(initialIntegrations);
  const dirty = editsBesidesPrompt || prompt !== basePrompt;
  const placeholders = promptPlaceholders(prompt);
  const placeholderList = format.list(placeholders);
  const unsaved = useUnsavedChangesGuard({ isDirty: dirty && !saving });

  function buildInChat() {
    const text = prompt.trim();
    const open = () => {
      const href = handOffScheduledTaskToChat(
        text ? tBuild("promptWithDraft", { prompt: text }) : tBuild("prompt")
      );
      // The form stays as it is, so the user can try again or copy the text.
      if (href) navigation.go(href);
      else toast.error(tBuild("handoffFailed"));
    };
    if (editsBesidesPrompt) unsaved.requestLeave(open);
    else open();
  }

  // A blocked sign-in tab moves the sign-in to this page, so the form waits
  // in session storage for the sign-in to return here. Without a saved draft
  // the sign-in does not leave the page, so no edit is lost.
  // The sign-in starts before the page leaves, so the draft takes the form
  // as it is then, not as it was at the click.
  const formNow = {
    name,
    prompt,
    mentions,
    mode,
    payload,
    integrations,
    pageId,
  };
  const form = useRef(formNow);
  useEffect(() => {
    form.current = formNow;
  });
  // A slow sign-in start can end after a save or after the form closed;
  // then the sign-in must not leave the page.
  const mounted = useRef(true);
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);
  function keepDraftForRedirect(connectingId: number): boolean {
    if (!mounted.current || savingRef.current) return false;
    const { integrations: links, ...fields } = form.current;
    const kept = writeDraft<RedirectDraft>(
      redirectDraftKey,
      { ...fields, integrations: { links, connectingId } },
      () => false
    );
    if (kept) unsaved.allowUnload();
    return kept;
  }

  function changeSchedule(nextMode: EditorMode, next: EditorPayload) {
    setSaveError(null);
    setMode(nextMode);
    setPayload(next);
  }

  const changeIntegrations = useCallback((next: TaskIntegrationLink[]) => {
    setIntegrations(next);
    setInitialIntegrations((was) => was ?? next);
  }, []);
  const canSave =
    !nameError &&
    !promptError &&
    !scheduleProblem &&
    // A refusal blocks the save only while it is for the current schedule.
    // Without one, the save checks the schedule again.
    !preview?.error &&
    integrations !== null &&
    !saving;

  async function save(runNow: boolean) {
    if (!canSave || integrations === null || savingRef.current) return;
    savingRef.current = true;
    setSaving(true);
    const fields = {
      name: name.trim(),
      prompt: prompt.trim(),
      // The `/` menu offers no agents, and a task keeps none.
      mentions: requestMentions(mentions).filter(
        (mention) => mention.type !== "agent"
      ),
      integrations,
    };
    const schedule = {
      editor_mode: mode,
      editor_payload: payload,
      timezone: timeZone,
    };
    try {
      const saved = task
        ? await updateScheduledTask(task.id, {
            ...fields,
            ...(scheduleChanged && schedule),
            // A save sends the page only when the user changed it, so a
            // page that is gone stays until the user takes it off.
            ...(pageId !== basePageId && { page_id: pageId }),
          })
        : await createScheduledTask({
            ...fields,
            ...schedule,
            // A new task has no page field while hosted pages are off, so
            // it names no page then.
            ...(pageId !== null && hostedPages && { page_id: pageId }),
            run_immediately: runNow,
          });
      await Promise.all([
        mutate(SWR_KEYS.chatScheduledTask(saved.id), saved, {
          revalidate: false,
        }),
        mutate(SWR_KEYS.chatScheduledTaskActionPolicies(saved.id)),
        revalidateScheduledRunViews(saved.id),
      ]);
      if (task && runNow) {
        await startRun(saved.id, {
          started: t("toasts.updatedAndRun"),
          inProgress: {
            title: t("toasts.updated"),
            description: t("toasts.updatedRunInProgress"),
          },
          failed: t("toasts.updatedRunFailed"),
          unconfirmed: {
            title: t("toasts.updated"),
            description: t("toasts.updatedRunUnconfirmed"),
          },
        });
      } else {
        toast.success(
          task
            ? t("toasts.updated")
            : t(runNow ? "toasts.createdAndRun" : "toasts.created")
        );
      }
      navigation.go(scheduledTaskHref(saved.id));
    } catch (err) {
      setSaveError(err instanceof Error ? err.message : t("toasts.saveFailed"));
      savingRef.current = false;
      setSaving(false);
    }
  }

  return (
    <SettingsLayouts.Root width="lg">
      <SettingsLayouts.Header
        trail={
          task
            ? [
                tasksCrumb,
                { label: task.name, href: scheduledTaskHref(task.id) },
              ]
            : [tasksCrumb]
        }
        title={task ? t("editTitle") : t("newTitle")}
        description={t("description")}
        divider
        stackActionsOnMobile
        actions={[
          <Button
            key="run"
            prominence="secondary"
            disabled={!canSave}
            onClick={() => void save(true)}
            data-testid="save-and-run-scheduled-task"
          >
            {t("saveAndRun")}
          </Button>,
          <Button
            key="save"
            disabled={!canSave}
            onClick={() => void save(false)}
            data-testid="save-scheduled-task"
          >
            {t("save")}
          </Button>,
        ]}
      />
      {/* Edits made while a save is pending would not be saved. */}
      <SettingsLayouts.Body
        gap={4}
        inert={saving}
        data-testid="scheduled-task-form"
      >
        {saveError && (
          <div role="alert">
            <MessageCard
              variant="error"
              title={t("toasts.saveFailed")}
              description={saveError}
            />
          </div>
        )}
        <DetailSection title={t("detailsTitle")}>
          <InputVertical withLabel title={t("fields.name.label")}>
            <InputTypeIn
              value={name}
              onChange={(event) => {
                setSaveError(null);
                setName(event.target.value);
              }}
              onBlur={() => setTouched((was) => ({ ...was, name: true }))}
              placeholder={t("fields.name.placeholder")}
              variant={touched.name && nameError ? "error" : undefined}
              data-testid="scheduled-task-name"
            />
            {touched.name && nameError && (
              <Text as="p" font="secondary-body" color="status-error-05">
                {nameError}
              </Text>
            )}
          </InputVertical>
          <InputVertical
            title={t("fields.prompt.label")}
            description={t("fields.prompt.description")}
          >
            <PromptInput
              value={prompt}
              mentions={mentions}
              onChange={(text, picks) => {
                setSaveError(null);
                setPrompt(text);
                setMentions(picks);
              }}
              onBlur={() => setTouched((was) => ({ ...was, prompt: true }))}
              placeholder={t("fields.prompt.placeholder")}
              ariaLabel={t("fields.prompt.label")}
              integrationIds={(integrations ?? []).map(
                (link) => link.integration_id
              )}
              rows={6}
              maxRows={12}
              variant={touched.prompt && promptError ? "error" : undefined}
              data-testid="scheduled-task-prompt"
            />
            {touched.prompt && promptError ? (
              <Text as="p" font="secondary-body" color="status-error-05">
                {promptError}
              </Text>
            ) : (
              placeholders.length > 0 && (
                <Text
                  as="p"
                  font="secondary-body"
                  color="status-warning-05"
                  data-testid="scheduled-task-placeholders"
                >
                  {t("fields.prompt.placeholders", {
                    placeholders: placeholderList,
                  })}
                </Text>
              )
            )}
            {!task && (
              <Text as="p" font="secondary-body" color="text-03">
                {richNodes(
                  <>
                    {tBuild("footer")}{" "}
                    <LinkButton external={false} onClick={buildInChat}>
                      {tBuild("button", { appName })}
                    </LinkButton>
                  </>
                )}
              </Text>
            )}
          </InputVertical>
        </DetailSection>
        <DetailSection title={t("fields.schedule.label")}>
          <InputVertical title={t("fields.schedule.label")}>
            {scheduleReadOnly ? (
              <Section height="auto" alignItems="start" gap={2}>
                <Text
                  as="p"
                  font="main-ui-body"
                  data-testid="read-only-schedule"
                >
                  {timeFormat.schedule(task)}
                </Text>
                <Text as="p" font="secondary-body" color="text-03">
                  {task.status === "COMPLETED"
                    ? t("fields.schedule.completed")
                    : t("fields.schedule.readOnly")}
                </Text>
                {task.next_runs.length > 0 && (
                  <Text as="p" font="secondary-body" color="text-03">
                    {t("fields.schedule.nextRuns", {
                      timeZone: task.timezone,
                      runs: format.list(
                        task.next_runs.map((run) =>
                          timeFormat.absolute(run, task.timezone)
                        )
                      ),
                    })}
                  </Text>
                )}
              </Section>
            ) : (
              <ScheduleEditor
                mode={mode}
                payload={payload}
                onChange={changeSchedule}
                error={
                  scheduleProblem
                    ? tScheduleEditor(
                        `errors.${scheduleProblem}`,
                        minimumIntervalArgs(minIntervalMinutes)
                      )
                    : null
                }
                allowAdvanced
                timeZone={scheduleTimeZone}
                preview={preview}
                minIntervalMinutes={minIntervalMinutes}
                savedRuns={scheduleChanged ? undefined : savedRuns}
                paused={task?.status === "PAUSED"}
              />
            )}
            {(scheduleReadOnly ||
              (task && scheduleChanged && task.timezone !== timeZone)) && (
              <Text
                as="p"
                font="secondary-body"
                color="text-03"
                data-testid="schedule-time-zone"
              >
                {task && !scheduleReadOnly
                  ? t("fields.schedule.timeZoneChange", {
                      timeZone,
                      taskTimeZone: task.timezone,
                    })
                  : t("fields.schedule.timeZone", {
                      timeZone: task?.timezone ?? timeZone,
                    })}
              </Text>
            )}
          </InputVertical>
        </DetailSection>
        <TaskPagePicker
          value={pageId}
          onChange={(next) => {
            setSaveError(null);
            setPageId(next);
          }}
          saved={task?.page ?? null}
        />
        <TaskActionPolicies
          taskId={task?.id ?? null}
          value={integrations}
          onChange={changeIntegrations}
          onEdit={() => setSaveError(null)}
          url={
            task
              ? SWR_KEYS.chatScheduledTaskActionPolicies(task.id)
              : SWR_KEYS.chatScheduledTaskCatalog
          }
          problems={task?.integration_problems}
          restored={
            restored
              ? {
                  ...restored.integrations,
                  // A redirect before the list loaded kept no links.
                  links:
                    restored.integrations.links ?? draft?.integrations ?? null,
                  copied: draft?.integrations,
                }
              : draft?.integrations
                ? { links: draft.integrations, connectingId: null }
                : null
          }
          onRedirect={keepDraftForRedirect}
          suggested={draft?.integration}
        />
      </SettingsLayouts.Body>
      <UnsavedChangesModal
        open={unsaved.confirmationOpen}
        onCancel={unsaved.cancelLeave}
        onDiscard={unsaved.discardAndLeave}
      />
    </SettingsLayouts.Root>
  );
}
