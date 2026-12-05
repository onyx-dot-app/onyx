/**
 * Pure helpers for the schedule editor.
 *
 * - `scheduleError`: why an editor payload cannot be saved, or null.
 *
 * The backend decodes a stored rule into the editor mode and payload
 * (`editor_state` of a task).
 *
 * Times are local times of the task time zone. Weekday convention:
 * 0=Sunday .. 6=Saturday (cron / backend).
 */

import type { EditorMode, EditorPayload } from "@/lib/scheduledTasks/taskTypes";

/** Stable validation codes; callers map each to `scheduledTasks.scheduleEditor.errors.<code>`. */
type ScheduleErrorCode =
  | "intervalNotPositiveInteger"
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

export function scheduleError(
  mode: EditorMode,
  payload: EditorPayload
): ScheduleErrorCode | null {
  // A payload of another mode fails as an empty one of this mode would.
  switch (mode) {
    case "interval": {
      if (!("unit" in payload)) return "intervalNotPositiveInteger";
      const every = Number(payload.every);
      if (!Number.isInteger(every) || every < 1) {
        return "intervalNotPositiveInteger";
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
