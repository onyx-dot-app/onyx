"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import useSWR, { mutate } from "swr";
import { useFormatter, useTranslations } from "next-intl";
import {
  Button,
  Card,
  Divider,
  InputTextArea,
  InputTypeIn,
  Text,
} from "@opal/components";
import { InputVertical, Section, SettingsLayouts, toast } from "@opal/layouts";
import { SvgClock } from "@opal/icons";
import { useNavigation, useSearchParams } from "@opal/navigation";
import ScheduleEditor from "@/sections/scheduledTasks/ScheduleEditor";
import TaskActionPolicies, {
  type RestoredIntegrations,
} from "@/sections/scheduledTasks/TaskActionPolicies";
import { scheduleError } from "@/lib/scheduledTasks/schedule";
import type {
  EditorMode,
  EditorPayload,
  TaskIntegrationLink,
} from "@/lib/scheduledTasks/taskTypes";
import { errorHandlingFetcher } from "@/lib/fetcher";
import {
  revalidateScheduledRunViews,
  useBrowserTimeZone,
  useScheduledTaskFormat,
} from "@/lib/scheduledTasks/hooks";
import {
  SCHEDULED_TASKS_PATH,
  scheduledTaskHref,
} from "@/lib/scheduledTasks/paths";
import {
  createScheduledTask,
  updateScheduledTask,
} from "@/lib/scheduledTasks/svc";
import type { ScheduledTaskDetail } from "@/lib/scheduledTasks/types";
import {
  isScheduledTaskTemplateId,
  SCHEDULED_TASK_TEMPLATES,
} from "@/lib/scheduledTasks/templates";
import { SWR_KEYS } from "@/lib/swr-keys";
import { BackLink } from "@/sections/customize/CustomizeDetailLayout";
import UnsavedChangesModal from "@/sections/modals/UnsavedChangesModal";
import useUnsavedChangesGuard from "@/hooks/useUnsavedChangesGuard";
import { clearDraft, draftKey, readDraft, writeDraft } from "@/hooks/useDraft";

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

const DEFAULT_SCHEDULE: { mode: EditorMode; payload: EditorPayload } = {
  mode: "interval",
  payload: { unit: "hours", every: 1 },
};

/** A new task's starting values, from a suggestion. */
interface TaskDraft {
  name: string;
  prompt: string;
  mode: EditorMode;
  payload: EditorPayload;
}

/** The form as a sign-in redirect left it, kept in session storage until
 * the callback returns to the editor. */
interface RedirectDraft {
  name: string;
  prompt: string;
  mode: EditorMode;
  payload: EditorPayload;
  integrations: RestoredIntegrations;
}

export default function ScheduledTaskEditor({
  taskId,
}: ScheduledTaskEditorProps) {
  const t = useTranslations("scheduledTasks.editor");
  const tTemplates = useTranslations("scheduledTasks.templates");
  const templateId = useSearchParams().get("template");
  const draft: TaskDraft | undefined =
    !taskId && isScheduledTaskTemplateId(templateId)
      ? {
          name: tTemplates(`${templateId}.title`),
          prompt: tTemplates(`${templateId}.prompt`),
          mode: "daily_weekly",
          payload: SCHEDULED_TASK_TEMPLATES[templateId].schedule,
        }
      : undefined;
  const { data, error, isLoading } = useSWR<ScheduledTaskDetail>(
    taskId ? SWR_KEYS.chatScheduledTask(taskId) : null,
    errorHandlingFetcher,
    { revalidateOnFocus: false }
  );
  if (taskId && !data)
    return (
      <SettingsLayouts.Root
        loading={isLoading}
        error={error ? t("loadFailed") : false}
      >
        <SettingsLayouts.Header icon={SvgClock} title={t("editTitle")} />
        <SettingsLayouts.Body />
      </SettingsLayouts.Root>
    );
  return (
    <TaskForm
      key={data?.id ?? `new-${draft ? templateId : ""}`}
      task={data}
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
  const navigation = useNavigation();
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
  // A completed task keeps its schedule.
  const scheduleReadOnly =
    task !== undefined && (decoded === null || task.status === "COMPLETED");
  const initial = decoded ?? DEFAULT_SCHEDULE;
  const redirectDraftKey = draftKey("scheduledTask", task?.id ?? "new");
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
  const [name, setName] = useState(restored?.name ?? baseName);
  const [prompt, setPrompt] = useState(restored?.prompt ?? basePrompt);
  const [mode, setMode] = useState<EditorMode>(start.mode);
  const [payload, setPayload] = useState<EditorPayload>(start.payload);
  const [integrations, setIntegrations] = useState<
    TaskIntegrationLink[] | null
  >(null);
  // The integrations as first loaded, to tell whether the user changed them.
  const [initialIntegrations, setInitialIntegrations] = useState<
    TaskIntegrationLink[] | null
  >(null);
  // The last payload of each mode, so switching modes and back keeps it.
  const payloadByMode = useRef<Partial<Record<EditorMode, EditorPayload>>>({
    [initial.mode]: initial.payload,
    [start.mode]: start.payload,
  });
  // A mode switch restored a payload; the editor's default for the new mode
  // that follows in the same event must not replace it.
  const restoredPayload = useRef(false);
  const [touched, setTouched] = useState({ name: false, prompt: false });
  const [saving, setSaving] = useState(false);
  // State updates land on the next render; the ref stops a second click
  // in the same frame from sending a second save.
  const savingRef = useRef(false);

  const scheduleProblem = scheduleReadOnly
    ? null
    : scheduleError(mode, payload);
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
  const dirty =
    name !== baseName ||
    prompt !== basePrompt ||
    scheduleChanged ||
    JSON.stringify(integrations) !== JSON.stringify(initialIntegrations);
  const unsaved = useUnsavedChangesGuard({ isDirty: dirty && !saving });

  useEffect(() => {
    restoredPayload.current = false;
  }, [mode]);

  function changeMode(next: EditorMode) {
    payloadByMode.current[mode] = payload;
    setMode(next);
    const remembered = payloadByMode.current[next];
    if (remembered) {
      setPayload(remembered);
      restoredPayload.current = true;
    }
  }

  function changePayload(next: EditorPayload) {
    if (restoredPayload.current) return;
    setPayload(next);
  }

  // A blocked sign-in tab moves the sign-in to this page, so the form waits
  // in session storage for the callback to return here.
  function keepDraftForRedirect(connectingId: number) {
    writeDraft<RedirectDraft>(
      redirectDraftKey,
      {
        name,
        prompt,
        mode,
        payload,
        integrations: { links: integrations ?? [], connectingId },
      },
      () => false
    );
    unsaved.allowUnload();
  }

  const changeIntegrations = useCallback((next: TaskIntegrationLink[]) => {
    setIntegrations(next);
    setInitialIntegrations((was) => was ?? next);
  }, []);
  const canSave =
    !nameError &&
    !promptError &&
    !scheduleProblem &&
    integrations !== null &&
    !saving;

  async function save(runNow: boolean) {
    if (!canSave || integrations === null || savingRef.current) return;
    savingRef.current = true;
    setSaving(true);
    const fields = { name: name.trim(), prompt: prompt.trim(), integrations };
    const schedule = {
      editor_mode: mode,
      editor_payload: payload,
      timezone: timeZone,
    };
    try {
      const saved = task
        ? await updateScheduledTask(
            task.id,
            scheduleChanged ? { ...fields, ...schedule } : fields
          )
        : await createScheduledTask({
            ...fields,
            ...schedule,
            run_immediately: runNow,
          });
      await Promise.all([
        mutate(SWR_KEYS.chatScheduledTask(saved.id), saved, {
          revalidate: false,
        }),
        mutate(SWR_KEYS.chatScheduledTaskActionPolicies(saved.id)),
        revalidateScheduledRunViews(saved.id),
      ]);
      toast.success(
        task
          ? t("toasts.updated")
          : t(runNow ? "toasts.createdAndRun" : "toasts.created")
      );
      navigation.go(scheduledTaskHref(saved.id));
    } catch (err) {
      toast.error(err instanceof Error ? err.message : t("toasts.saveFailed"));
      savingRef.current = false;
      setSaving(false);
    }
  }

  return (
    <SettingsLayouts.Root>
      <SettingsLayouts.Header
        icon={SvgClock}
        title={task ? t("editTitle") : t("newTitle")}
        description={t("description")}
        back={
          <BackLink
            to={task ? scheduledTaskHref(task.id) : SCHEDULED_TASKS_PATH}
            label={t("back")}
          />
        }
        divider
        actions={[
          ...(task
            ? []
            : [
                <Button
                  key="run"
                  prominence="secondary"
                  disabled={!canSave}
                  onClick={() => void save(true)}
                  data-testid="save-and-run-scheduled-task"
                >
                  {t("saveAndRun")}
                </Button>,
              ]),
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
      <SettingsLayouts.Body inert={saving} data-testid="scheduled-task-form">
        <Section height="auto" alignItems="stretch">
          <InputVertical withLabel title={t("fields.name.label")}>
            <InputTypeIn
              value={name}
              onChange={(event) => setName(event.target.value)}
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
            withLabel
            title={t("fields.prompt.label")}
            description={t("fields.prompt.description")}
          >
            <InputTextArea
              value={prompt}
              onChange={(event) => setPrompt(event.target.value)}
              onBlur={() => setTouched((was) => ({ ...was, prompt: true }))}
              placeholder={t("fields.prompt.placeholder")}
              rows={6}
              autoResize
              maxRows={12}
              variant={touched.prompt && promptError ? "error" : undefined}
              data-testid="scheduled-task-prompt"
            />
            {touched.prompt && promptError && (
              <Text as="p" font="secondary-body" color="status-error-05">
                {promptError}
              </Text>
            )}
          </InputVertical>
        </Section>
        <Divider paddingParallel={0} paddingPerpendicular={0} />
        <InputVertical title={t("fields.schedule.label")}>
          {scheduleReadOnly ? (
            <Card padding={5} border="solid" rounding={4}>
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
            </Card>
          ) : (
            <ScheduleEditor
              mode={mode}
              onModeChange={changeMode}
              payload={payload}
              onPayloadChange={changePayload}
              error={
                scheduleProblem
                  ? tScheduleEditor(`errors.${scheduleProblem}`)
                  : null
              }
              allowAdvanced
              timeZone={task && !scheduleChanged ? task.timezone : timeZone}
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
        <Divider paddingParallel={0} paddingPerpendicular={0} />
        <TaskActionPolicies
          taskId={task?.id ?? null}
          value={integrations}
          onChange={changeIntegrations}
          restored={restored?.integrations}
          onRedirect={keepDraftForRedirect}
          url={
            task
              ? SWR_KEYS.chatScheduledTaskActionPolicies(task.id)
              : SWR_KEYS.chatScheduledTaskCatalog
          }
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
