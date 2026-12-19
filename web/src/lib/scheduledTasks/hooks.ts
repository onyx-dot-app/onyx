"use client";
import { useSeedRows, useSeeds } from "@/lib/dev/hooks";

import type {
  SchedulePreview,
  UnviewedTaskCountResponse,
} from "@onyx-ai/shared/api";
import { useEffect, useMemo, useState, useSyncExternalStore } from "react";
import { useFormatter, useTranslations } from "next-intl";
import useSWR, { mutate } from "swr";
import { useDeadline, useDebouncedValue } from "@opal/hooks";
import { useNavigation, usePathname, useSearchParams } from "@opal/navigation";
import { SvgArrowRight } from "@opal/icons";
import { toast } from "@opal/layouts";
import { subscribeToNothing } from "@/lib/app/hooks";
import { locationKey } from "@/lib/routes";
import type { SettingsTrailItem } from "@opal/layouts";
import { useAppPosition } from "@/lib/navigation/hooks";
import {
  SCHEDULED_TASKS_PATH,
  scheduledTaskHref,
} from "@/lib/scheduledTasks/paths";
import {
  listScheduledTaskRuns,
  runScheduledTaskNow,
} from "@/lib/scheduledTasks/svc";
import type {
  SchedulePreviewBody,
  TaskIntegrationProblem,
  TaskIntegrationView,
} from "@/lib/scheduledTasks/taskTypes";
import type {
  ScheduledRunContext,
  ScheduledTaskListItem,
  ScheduledTaskListResponse,
} from "@/lib/scheduledTasks/types";
import { SWR_KEYS } from "@/lib/swr-keys";
import { errorHandlingFetcher, FetchError } from "@/lib/fetcher";
import { previewSchedule } from "@/lib/scheduledTasks/svc";
import { useUnsavedChangesNavigation } from "@/providers/UnsavedChangesNavigationProvider";

const UNVIEWED_COUNT_REFRESH_INTERVAL_MS = 30000;
export const RUN_IN_FLIGHT_REFRESH_INTERVAL_MS = 5000;

function useUnviewedCount(key: string | null): number {
  const { data } = useSWR<UnviewedTaskCountResponse>(
    key,
    errorHandlingFetcher,
    {
      refreshInterval: UNVIEWED_COUNT_REFRESH_INTERVAL_MS,
      shouldRetryOnError: false,
    }
  );
  return data?.count ?? 0;
}

/** Number of the user's scheduled tasks with run results they have not opened. */
/** The number of tasks with runs the user has not viewed. */
export function useUnviewedChatScheduledTaskCount(): number {
  return useUnviewedCount(SWR_KEYS.chatScheduledTasksUnviewedCount);
}

/** Refresh every cache that shows viewed state for the runs of `taskId`. */
export async function revalidateScheduledRunViews(taskId: string) {
  const runsKey = SWR_KEYS.chatScheduledTaskRuns(taskId);
  await Promise.all([
    mutate(SWR_KEYS.chatScheduledTasksUnviewedCount),
    mutate(SWR_KEYS.chatScheduledTasks),
    mutate(SWR_KEYS.chatScheduledTask(taskId)),
    mutate((key) => typeof key === "string" && key.startsWith(runsKey)),
  ]);
}

/** The toast texts of a run start. Each one names the task. */
/** A toast title stays on one line, so a full sentence goes in the
 * description. */
export interface RunStartToast {
  title: string;
  description: string;
}

export interface RunStartMessages {
  started: string;
  inProgress: RunStartToast;
  failed: string;
  /** No answer came back, so the run can have started. */
  unconfirmed: RunStartToast;
}

/** Starts a run of a task, refreshes its views, and shows a toast. The
 * toast of a started run links to the run: to its chat once the worker
 * created it, else to the run history, where the queued run shows. */
// A proxy in front of the API can answer with these after the API queued
// the run, so they do not tell whether the run started.
const GATEWAY_ERROR_STATUSES = new Set([502, 503, 504]);

export function useStartScheduledRun() {
  const t = useTranslations("scheduledTasks.actions.toasts");
  const appPosition = useAppPosition();
  const navigation = useNavigation();
  const { requestNavigation } = useUnsavedChangesNavigation();

  async function openRun(taskId: string, runId: string) {
    const runs = await listScheduledTaskRuns(taskId, { limit: 10 }).catch(
      () => null
    );
    const chatId = runs?.items.find((run) => run.id === runId)?.chat_session_id;
    requestNavigation(() => {
      if (chatId) appPosition.openScheduledRun(taskId, chatId);
      else navigation.go(scheduledTaskHref(taskId));
    });
  }

  return async function startRun(
    taskId: string,
    messages: RunStartMessages
  ): Promise<void> {
    let runId: string | null = null;
    let error: unknown = null;
    try {
      runId = (await runScheduledTaskNow(taskId)).run_id;
    } catch (err) {
      error = err;
    }
    // Before the toast: a caller that navigates when this returns must not
    // replace the page that View run opened.
    await revalidateScheduledRunViews(taskId);
    if (runId !== null) {
      const started = runId;
      const toastId = toast.success(messages.started, {
        action: {
          icon: SvgArrowRight,
          label: t("viewRun"),
          showLabel: true,
          onClick: () => {
            toast.dismiss(toastId);
            void openRun(taskId, started);
          },
        },
      });
    } else if (error instanceof FetchError && error.status === 409) {
      toast.warning(messages.inProgress.title, {
        description: messages.inProgress.description,
      });
    } else if (
      error instanceof FetchError &&
      !GATEWAY_ERROR_STATUSES.has(error.status)
    ) {
      toast.error(messages.failed, { description: error.message });
    } else {
      toast.warning(messages.unconfirmed.title, {
        description: messages.unconfirmed.description,
      });
    }
  };
}

/** How often task pages refetch a task, whose runs and next run move in
 * the background. */
export const TASK_REFRESH_INTERVAL_MS = 30_000;

/** The user's scheduled tasks that run in chat. A run in flight changes
 * within seconds, so the list refetches faster while one is. */
export function useScheduledTasks() {
  const result = useSWR<ScheduledTaskListResponse, Error>(
    SWR_KEYS.chatScheduledTasks,
    errorHandlingFetcher,
    {
      refreshInterval: (latest) =>
        latest?.items.some(
          (task) =>
            task.last_run?.status === "QUEUED" ||
            task.last_run?.status === "RUNNING"
        )
          ? RUN_IN_FLIGHT_REFRESH_INTERVAL_MS
          : TASK_REFRESH_INTERVAL_MS,
    }
  );
  const seeds = useSeeds().automations;
  const items = useSeedRows(seeds ? result.data?.items : undefined, seeds);
  const data = useMemo(() => (items ? { items } : undefined), [items]);
  return seeds ? { ...result, data } : result;
}

/** The scheduled run a chat belongs to; null for a chat that no task
 * created. */
export function useScheduledRunOfChat(chatSessionId: string | null) {
  return useSWR<ScheduledRunContext | null>(
    chatSessionId ? SWR_KEYS.chatScheduledRun(chatSessionId) : null,
    errorHandlingFetcher,
    {
      revalidateOnFocus: false,
      shouldRetryOnError: false,
      refreshInterval: (data) =>
        data?.status === "RUNNING" || data?.status === "AWAITING_APPROVAL"
          ? RUN_IN_FLIGHT_REFRESH_INTERVAL_MS
          : 0,
    }
  );
}

const TIME_RE = /^(\d{1,2}):(\d{2})$/;
// 2024-01-07 is a Sunday, so day `d` of this week is weekday `d` in cron.
const SUNDAY = { year: 2024, month: 0, day: 7 };

/** The browser's IANA time zone; UTC while rendering on the server, so the
 * markup of the server and the first client render are the same. */
export function useBrowserTimeZone(): string {
  return useSyncExternalStore(
    subscribeToNothing,
    () => Intl.DateTimeFormat().resolvedOptions().timeZone,
    () => "UTC"
  );
}

// The editor sends a schedule for its next runs once the user stops typing.
const SCHEDULE_PREVIEW_DELAY_MS = 300;
// How long the editor waits before asking again when the server returns a run
// that already looks passed on the browser clock (for example, clock skew).
const SCHEDULE_PREVIEW_OVERDUE_RETRY_MS = 30_000;

/** What a save of the schedule in the editor would store, from the server,
 * which compiles it as a save does: its next runs, or the reason that a save
 * refuses it. Null until the answer to this editor's request for this
 * schedule arrives, when `schedule` is null, and when the check fails. An
 * answer expires at its first run, and the editor then asks again. */
export function useSchedulePreview(
  schedule: SchedulePreviewBody | null
): SchedulePreview | null {
  const key = schedule ? JSON.stringify(schedule) : null;
  // One object per schedule, so the debounce sees a value change only when
  // the schedule changes.
  const stable = useMemo(() => schedule, [key]);
  const settled = useDebouncedValue(stable, SCHEDULE_PREVIEW_DELAY_MS);
  const settledKey = settled ? JSON.stringify(settled) : null;
  // Each request owns its answer; a request that a newer one replaces, or
  // that the editor drops, sets nothing.
  const [answer, setAnswer] = useState<{
    key: string;
    preview: SchedulePreview;
    refreshAt: number | null;
  } | null>(null);
  const [round, setRound] = useState(0);
  useEffect(() => {
    if (settled === null || settledKey === null) return;
    let live = true;
    previewSchedule(settled).then(
      (preview) => {
        if (!live) return;
        const firstRun = preview.next_runs[0];
        const firstMs = firstRun ? Date.parse(firstRun) : Number.NaN;
        const now = Date.now();
        const refreshAt = Number.isFinite(firstMs)
          ? firstMs > now
            ? firstMs
            : now + SCHEDULE_PREVIEW_OVERDUE_RETRY_MS
          : null;
        setAnswer({ key: settledKey, preview, refreshAt });
      },
      () => {
        if (live) setAnswer(null);
      }
    );
    return () => {
      live = false;
      setAnswer(null);
    };
  }, [settledKey, round]);
  useDeadline(answer?.refreshAt ?? null, () => setRound((was) => was + 1));
  return answer && answer.key === key ? answer.preview : null;
}

/** Formats task schedules and run times in the user's locale and time zone. */
export function useScheduledTaskFormat() {
  const t = useTranslations("scheduledTasks.schedule");
  const format = useFormatter();
  // next-intl formats in the server's zone unless told otherwise.
  const timeZone = useBrowserTimeZone();

  function timeOfDay(value: string | null | undefined): string {
    const match = value ? TIME_RE.exec(value) : null;
    if (!match) return "";
    return format.dateTime(
      new Date(2024, 0, 1, Number(match[1]), Number(match[2])),
      { timeStyle: "short", timeZone }
    );
  }

  /** A time on some weekdays (0 is Sunday); every day for none or all. */
  function onDays(time: string, weekdays: readonly number[]): string {
    const days = Array.from(new Set(weekdays)).sort((a, b) => a - b);
    if (days.length === 0 || days.length === 7) return t("daily", { time });
    return t("weekly", {
      time,
      days: format.list(
        days.map((day) =>
          format.dateTime(
            new Date(SUNDAY.year, SUNDAY.month, SUNDAY.day + day),
            { weekday: "short", timeZone }
          )
        )
      ),
    });
  }

  /** A cron that runs at one time on some weekdays, such as `0 9 * * 1-5`,
   * as a time and weekdays (0 is Sunday); null for another cron, which
   * shows the server's description. */
  function simpleCron(cron: string): { time: string; days: number[] } | null {
    const [minute, hour, monthDay, month, weekday, ...rest] = cron
      .trim()
      .split(/\s+/);
    if (
      rest.length ||
      minute === undefined ||
      hour === undefined ||
      weekday === undefined
    )
      return null;
    if (monthDay !== "*" || month !== "*") return null;
    if (!/^\d{1,2}$/.test(minute) || !/^\d{1,2}$/.test(hour)) return null;
    if (Number(minute) > 59 || Number(hour) > 23) return null;
    const days: number[] = [];
    if (weekday !== "*") {
      for (const part of weekday.split(",")) {
        const range = /^(\d)(?:-(\d))?$/.exec(part);
        if (!range) return null;
        const from = Number(range[1]);
        const to = Number(range[2] ?? range[1]);
        if (from > to || to > 7) return null;
        for (let day = from; day <= to; day++) days.push(day % 7);
      }
    }
    return {
      time: timeOfDay(`${hour.padStart(2, "0")}:${minute.padStart(2, "0")}`),
      days,
    };
  }

  return {
    /** The schedule in words. Times are local times of the task time zone.
     * A cron that `simpleCron` cannot read, and a rule that the editor
     * cannot show, use the server's description, which is in English. */
    schedule(
      task: Pick<
        ScheduledTaskListItem,
        "editor_state" | "human_readable_schedule"
      >
    ): string {
      if (!task.editor_state) return task.human_readable_schedule;
      const { mode: shown, payload } = task.editor_state;
      if ("cron" in payload) {
        const simple = simpleCron(payload.cron);
        return simple
          ? onDays(simple.time, simple.days)
          : task.human_readable_schedule;
      }
      if ("unit" in payload && shown === "interval") {
        if (payload.unit === "days")
          return t("everyDays", {
            count: payload.every,
            time: timeOfDay(payload.time_of_day),
          });
        return payload.unit === "minutes"
          ? t("everyMinutes", { count: payload.every })
          : t("everyHours", { count: payload.every });
      }
      if (!("weekdays" in payload)) return task.human_readable_schedule;
      return onDays(timeOfDay(payload.time_of_day), payload.weekdays ?? []);
    },
    /** A time in the viewer's zone. A time of a task's schedule passes the
     * task's zone, the zone that the schedule names. */
    absolute(iso: string, zone: string = timeZone): string {
      return format.dateTime(new Date(iso), {
        dateStyle: "medium",
        timeStyle: "short",
        timeZone: zone,
      });
    },
    /** Pass `now` from `useNowMinute` when the label must move on. */
    relative(iso: string, now: number = Date.now()): string {
      return format.relativeTime(new Date(iso), {
        now: new Date(now),
        style: "narrow",
      });
    },
  };
}

/** The first page in a task page's trail: the Scheduled Tasks list. */
export function useTasksCrumb(): SettingsTrailItem {
  const t = useTranslations("scheduledTasks.detail");
  return { label: t("back"), href: SCHEDULED_TASKS_PATH };
}

/** One sentence for each problem of a task's integrations. */
export function useIntegrationProblemText(): (
  problem: TaskIntegrationProblem
) => string {
  const t = useTranslations("scheduledTasks.integrationProblems");
  return (problem) => t(`kind.${problem.kind}`, { name: problem.name });
}

/** Why a run cannot use a listed integration, or null when it can. */
export function useIntegrationViewProblem(): (
  integration: TaskIntegrationView
) => string | null {
  const t = useTranslations("actionPolicies");
  return (integration) =>
    integration.status.state !== "connected"
      ? (integration.status.reason ??
        t("needsSignIn", { name: integration.name }))
      : integration.runnable
        ? null
        : t("notRunnable", { name: integration.name });
}

/** Where a sign-in returns: this page with its query, such as a template. */
export function useReturnPath(): string {
  const pathname = usePathname();
  const searchParams = useSearchParams();
  return locationKey(pathname, searchParams.toString());
}
