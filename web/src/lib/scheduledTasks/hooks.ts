"use client";
import { useSeedRows, useSeeds } from "@/sections/dev/seedData";

import type { UnviewedTaskCountResponse } from "@onyx-ai/shared/api";
import { useMemo, useSyncExternalStore } from "react";
import { useFormatter, useTranslations } from "next-intl";
import useSWR, { mutate } from "swr";
import { usePathname, useSearchParams } from "@opal/navigation";
import { subscribeToNothing } from "@/lib/app/hooks";
import { locationKey } from "@/lib/routes";
import type { SettingsTrailItem } from "@opal/layouts";
import { SCHEDULED_TASKS_PATH } from "@/lib/scheduledTasks/paths";
import type {
  TaskIntegrationProblem,
  TaskIntegrationView,
} from "@/lib/scheduledTasks/taskTypes";
import type {
  ScheduledRunContext,
  ScheduledTaskListItem,
  ScheduledTaskListResponse,
} from "@/lib/scheduledTasks/types";
import { SWR_KEYS } from "@/lib/swr-keys";
import { errorHandlingFetcher } from "@/lib/fetcher";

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

  return {
    /** The schedule in words. Times are local times of the task time zone.
     * A rule that the editor cannot show uses the server's description. */
    schedule(
      task: Pick<
        ScheduledTaskListItem,
        "editor_state" | "human_readable_schedule"
      >
    ): string {
      if (!task.editor_state) return task.human_readable_schedule;
      const { mode: shown, payload } = task.editor_state;
      if ("cron" in payload) return t("cron", { cron: payload.cron });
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
      const time = timeOfDay(payload.time_of_day);
      const days = Array.from(new Set(payload.weekdays)).sort((a, b) => a - b);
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
    relative(iso: string): string {
      return format.relativeTime(new Date(iso), {
        now: new Date(),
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
