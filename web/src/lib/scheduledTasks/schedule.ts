/**
 * Pure helpers for the schedule editor.
 *
 * - `scheduleError`: why an editor payload cannot be saved, or null.
 * - `intervalMinutes`: the minutes between two runs of an interval.
 * - `minimumIntervalArgs`: the ICU arguments that name a minimum interval.
 *
 * The backend decodes a stored rule into the editor mode and payload
 * (`editor_state` of a task).
 *
 * Times are local times of the task time zone. Weekday convention:
 * 0=Sunday .. 6=Saturday (cron / backend).
 */

import type {
  EditorMode,
  EditorPayload,
  IntervalPayload,
} from "@/lib/scheduledTasks/taskTypes";

/** Stable validation codes; callers map each to `scheduledTasks.scheduleEditor.errors.<code>`. */
type ScheduleErrorCode =
  | "intervalNotPositiveInteger"
  | "intervalBelowMinimum"
  | "dayIntervalTimeRequired"
  | "timeRequired"
  | "weekdayOutOfRange"
  | "cronRequired"
  | "cronFieldCount";

const TIME_RE = /^([01]?\d|2[0-3]):([0-5]\d)$/;

function parseTimeOfDay(value: string | null | undefined): {
  hour: number;
  minute: number;
} | null {
  if (!value) return null;
  const m = TIME_RE.exec(value);
  if (!m) return null;
  return { hour: Number(m[1]), minute: Number(m[2]) };
}

const UNIT_MINUTES = { minutes: 1, hours: 60, days: 24 * 60 } as const;

export function intervalMinutes(payload: IntervalPayload): number {
  return payload.every * UNIT_MINUTES[payload.unit];
}

/** The arguments of a message that names `minutes` as a duration: in hours
 * when it is a whole number of hours. */
export function minimumIntervalArgs(minutes: number): {
  unit: "hours" | "minutes";
  count: number;
} {
  return minutes % 60 === 0
    ? { unit: "hours", count: minutes / 60 }
    : { unit: "minutes", count: minutes };
}

/** `minIntervalMinutes` is the server's shortest time between two runs;
 * 0 means no limit. Only an interval can break it before a server check:
 * a daily or weekly time runs at most once a day, which is the largest
 * minimum. */
export function scheduleError(
  mode: EditorMode,
  payload: EditorPayload,
  minIntervalMinutes = 0
): ScheduleErrorCode | null {
  // A payload of another mode fails as an empty one of this mode would.
  switch (mode) {
    case "interval": {
      if (!("unit" in payload)) return "intervalNotPositiveInteger";
      const every = Number(payload.every);
      if (!Number.isInteger(every) || every < 1) {
        return "intervalNotPositiveInteger";
      }
      if (intervalMinutes(payload) < minIntervalMinutes) {
        return "intervalBelowMinimum";
      }
      return payload.unit === "days" && !parseTimeOfDay(payload.time_of_day)
        ? "dayIntervalTimeRequired"
        : null;
    }
    case "daily_weekly": {
      if (!("weekdays" in payload) || !parseTimeOfDay(payload.time_of_day)) {
        return "timeRequired";
      }
      return payload.weekdays.every(
        (d) => Number.isInteger(d) && d >= 0 && d <= 6
      )
        ? null
        : "weekdayOutOfRange";
    }
    case "advanced": {
      const expr = "cron" in payload ? payload.cron.trim() : "";
      if (!expr) return "cronRequired";
      return expr.split(/\s+/).length === 5 ? null : "cronFieldCount";
    }
  }
}
