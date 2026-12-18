"use client";

import { useEffect, useRef, useState, type ReactNode } from "react";
import { useTranslations } from "next-intl";
import {
  Card,
  InputSingleSelect,
  InputTypeIn,
  SelectButton,
  Text,
} from "@opal/components";
import { Section } from "@opal/layouts";
import { SvgAlertTriangle, SvgClock } from "@opal/icons";
import type { RichStr } from "@opal/types";
import { scheduleError } from "@/lib/scheduledTasks/schedule";
import {
  useSchedulePreview,
  useScheduledTaskFormat,
} from "@/lib/scheduledTasks/hooks";
import type {
  DailyWeeklyPayload,
  EditorMode,
  EditorPayload,
  IntervalPayload,
  IntervalUnit,
} from "@/lib/scheduledTasks/taskTypes";

const WEEKDAY_LABELS = [
  { value: 0, key: "sun" },
  { value: 1, key: "mon" },
  { value: 2, key: "tue" },
  { value: 3, key: "wed" },
  { value: 4, key: "thu" },
  { value: 5, key: "fri" },
  { value: 6, key: "sat" },
] as const;

const EVERY_DAY = [0, 1, 2, 3, 4, 5, 6];
const WEEKDAYS = [1, 2, 3, 4, 5];
const DEFAULT_TIME = "09:00";
const HOURLY: IntervalPayload = { unit: "hours", every: 1 };
const DEFAULT_INTERVAL: IntervalPayload = { unit: "hours", every: 2 };

const FREQUENCIES = [
  "hourly",
  "daily",
  "weekdays",
  "weekly",
  "interval",
  "cron",
] as const;
type Frequency = (typeof FREQUENCIES)[number];

function isFrequency(value: string): value is Frequency {
  return FREQUENCIES.some((frequency) => frequency === value);
}

function sameDays(days: readonly number[], expected: readonly number[]) {
  const set = new Set(days);
  return set.size === expected.length && expected.every((day) => set.has(day));
}

/** The preset that shows a stored schedule. */
function frequencyOf(mode: EditorMode, payload: EditorPayload): Frequency {
  if (mode === "advanced") return "cron";
  if (mode === "interval")
    return "unit" in payload &&
      payload.unit === HOURLY.unit &&
      payload.every === HOURLY.every
      ? "hourly"
      : "interval";
  const days = "weekdays" in payload ? payload.weekdays : [];
  if (days.length === 0 || sameDays(days, EVERY_DAY)) return "daily";
  return sameDays(days, WEEKDAYS) ? "weekdays" : "weekly";
}

/** A daily or weekly time as cron, which runs at the same local times. */
function cronOf(payload: DailyWeeklyPayload): string {
  const [hour, minute] = payload.time_of_day.split(":");
  const days =
    Array.from(new Set(payload.weekdays))
      .sort((a, b) => a - b)
      .join(",") || "*";
  return `${Number(minute)} ${Number(hour)} * * ${days}`;
}

const RUNS_CLOCK_MS = 60_000;
// The dispatcher starts a due run within this time of its dispatch time.
const DISPATCH_PICKUP_MS = 2 * 60_000;

interface ScheduleEditorProps {
  mode: EditorMode;
  payload: EditorPayload;
  onChange: (mode: EditorMode, payload: EditorPayload) => void;
  error?: string | null;
  /** Offer a raw cron expression. */
  allowAdvanced?: boolean;
  /** The IANA time zone of the times in the editor. */
  timeZone: string;
  /** The next runs of the saved schedule, while the user has not changed it.
   * A preview counts an interval from now, not from the saved start. */
  savedRuns?: string[];
  /** Seconds after each of its times at which a saved run starts. A saved
   * time stays listed until then. */
  savedRunDelaySeconds?: number;
  /** A paused task runs at none of its times until the user resumes it. */
  paused?: boolean;
}

export default function ScheduleEditor({
  mode,
  payload,
  onChange,
  error,
  allowAdvanced = false,
  timeZone,
  savedRuns,
  savedRunDelaySeconds = 0,
  paused = false,
}: ScheduleEditorProps) {
  const t = useTranslations("scheduledTasks.scheduleEditor");
  const tInputSelect = useTranslations("common.inputSelect");
  const timeFormat = useScheduledTaskFormat();
  // The preset stays as chosen: picking Mon to Fri on "On chosen days"
  // must not turn the control into "Every weekday".
  const [frequency, setFrequency] = useState<Frequency>(() =>
    frequencyOf(mode, payload)
  );
  // The last values of each kind, so a preset switch and back keeps them.
  const remembered = useRef({
    time: "time_of_day" in payload ? payload.time_of_day : null,
    interval: "unit" in payload && frequency === "interval" ? payload : null,
    weeklyDays: "weekdays" in payload ? payload.weekdays : null,
    cron: "cron" in payload ? payload.cron : null,
  });
  function change(nextMode: EditorMode, next: EditorPayload) {
    if ("time_of_day" in next && next.time_of_day)
      remembered.current.time = next.time_of_day;
    if ("unit" in next && frequency === "interval")
      remembered.current.interval = next;
    if ("weekdays" in next && frequency === "weekly")
      remembered.current.weeklyDays = next.weekdays;
    if ("cron" in next) remembered.current.cron = next.cron;
    onChange(nextMode, next);
  }

  function choose(next: Frequency) {
    setFrequency(next);
    const time = remembered.current.time ?? DEFAULT_TIME;
    switch (next) {
      case "hourly":
        onChange("interval", HOURLY);
        return;
      case "interval":
        onChange("interval", remembered.current.interval ?? DEFAULT_INTERVAL);
        return;
      case "daily":
        onChange("daily_weekly", { time_of_day: time, weekdays: EVERY_DAY });
        return;
      case "weekdays":
        onChange("daily_weekly", { time_of_day: time, weekdays: WEEKDAYS });
        return;
      case "weekly":
        onChange("daily_weekly", {
          time_of_day: time,
          weekdays: remembered.current.weeklyDays ?? [1],
        });
        return;
      case "cron": {
        // A cron the user had wins. Else only a daily or weekly time has an
        // exact cron form; an interval counts from its start, which cron
        // cannot give.
        const cron =
          remembered.current.cron ??
          ("weekdays" in payload && scheduleError(mode, payload) === null
            ? cronOf(payload)
            : "");
        remembered.current.cron = cron;
        onChange("advanced", { cron });
        return;
      }
    }
  }

  const preview = useSchedulePreview(
    error || savedRuns || paused
      ? null
      : { editor_mode: mode, editor_payload: payload, timezone: timeZone }
  );
  // A run time that passes drops off; the preview brings later ones.
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), RUNS_CLOCK_MS);
    return () => clearInterval(timer);
  }, []);
  // A saved run stays pending until the dispatcher starts it; an unsaved
  // schedule has no run pending.
  const pendingMs = savedRuns
    ? savedRunDelaySeconds * 1000 + DISPATCH_PICKUP_MS
    : 0;
  const nextRuns = paused
    ? null
    : (savedRuns ?? preview)?.filter(
        (run) => Date.parse(run) + pendingMs > now
      );
  // The error takes the place of the summary, so the card keeps its height
  // while the user types. The next runs show once the server gives them.
  const status =
    error ||
    (nextRuns && nextRuns.length > 0
      ? // An interval counts from the save, so its times hold for a save now.
        t(
          mode === "interval" && !savedRuns ? "nextRunsIfSavedNow" : "nextRuns",
          {
            runs: nextRuns
              .map((run) => timeFormat.absolute(run, timeZone))
              .join(" · "),
          }
        )
      : timeFormat.schedule({
          editor_state: { mode, payload },
          // A cron that has no words shows as typed.
          human_readable_schedule: "cron" in payload ? payload.cron : "",
        }));
  const StatusIcon = error ? SvgAlertTriangle : SvgClock;

  return (
    <Section height="auto" alignItems="stretch" gap={4}>
      <Section
        height="auto"
        flexDirection="row"
        justifyContent="start"
        alignItems="end"
        gap={3}
        wrap
      >
        <Field label={t("frequency.label")} width={13}>
          <InputSingleSelect
            aria-label={t("frequency.label")}
            value={frequency}
            onValueChange={(value) => {
              if (isFrequency(value)) choose(value);
            }}
            placeholder={tInputSelect("placeholder.fallback")}
            options={FREQUENCIES.filter(
              (option) => option !== "cron" || allowAdvanced
            ).map((option) => ({
              value: option,
              title: t(`frequency.options.${option}`),
            }))}
            data-testid="schedule-frequency"
          />
        </Field>
        {frequency === "interval" && "unit" in payload && (
          <IntervalFields
            payload={payload}
            onChange={(next) => change("interval", next)}
          />
        )}
        {"weekdays" in payload && (
          <TimeField
            value={payload.time_of_day}
            onChange={(next) =>
              change("daily_weekly", { ...payload, time_of_day: next })
            }
          />
        )}
        {"cron" in payload && (
          <Field label={t("advanced.cronLabel")} grow>
            <InputTypeIn
              aria-label={t("advanced.cronLabel")}
              value={payload.cron}
              placeholder={t("advanced.placeholder")}
              onChange={(e) => change("advanced", { cron: e.target.value })}
              data-testid="advanced-cron"
            />
          </Field>
        )}
        {frequency === "weekly" && "weekdays" in payload && (
          <DayPicker
            days={payload.weekdays}
            onChange={(weekdays) =>
              change("daily_weekly", { ...payload, weekdays })
            }
          />
        )}
      </Section>
      <Card padding={3} rounding={3} color="background-tint-01">
        <Section
          height="auto"
          flexDirection="row"
          justifyContent="start"
          gap={2}
          role={error ? "alert" : undefined}
        >
          <StatusIcon
            size={16}
            className={
              error ? "shrink-0 text-status-error-05" : "shrink-0 text-text-03"
            }
          />
          <Section height="auto" alignItems="start" gap={0}>
            <Text
              as="p"
              font="secondary-body"
              color={error ? "status-error-05" : "text-03"}
              data-testid="schedule-summary"
            >
              {status}
            </Text>
            {!error && (
              <Text as="p" font="secondary-body" color="text-03">
                {t("timeZoneNote", { timeZone })}
              </Text>
            )}
          </Section>
        </Section>
      </Card>
    </Section>
  );
}

interface FieldProps {
  label: string | RichStr;
  /** Width as a spacing step; ignored with `grow`. */
  width?: number;
  grow?: boolean;
  children: ReactNode;
}

function Field({ label, width, grow, children }: FieldProps) {
  return (
    <Section
      width={grow ? "full" : width}
      height="auto"
      alignItems="stretch"
      gap={1}
      grow={grow ? 1 : undefined}
      basis={grow ? 12 : undefined}
    >
      <Text as="p" font="secondary-action" color="text-03">
        {label}
      </Text>
      {children}
    </Section>
  );
}

interface IntervalFieldsProps {
  payload: IntervalPayload;
  onChange: (payload: IntervalPayload) => void;
}

function IntervalFields({ payload, onChange }: IntervalFieldsProps) {
  const t = useTranslations("scheduledTasks.scheduleEditor");
  const tInputSelect = useTranslations("common.inputSelect");
  // Days take a time of day; the editor offers them only to a task that
  // already has them.
  const units: IntervalUnit[] =
    payload.unit === "days"
      ? ["minutes", "hours", "days"]
      : ["minutes", "hours"];
  return (
    <>
      <Field label={t("interval.everyLabel")} width={6}>
        <InputTypeIn
          type="number"
          min={1}
          aria-label={t("interval.everyLabel")}
          value={String(payload.every ?? 1)}
          onChange={(e) =>
            onChange({ ...payload, every: Number(e.target.value) || 1 })
          }
          data-testid="interval-every"
        />
      </Field>
      <Field label={t("interval.unitLabel")} width={9}>
        <InputSingleSelect
          aria-label={t("interval.unitLabel")}
          value={payload.unit}
          onValueChange={(unit) => {
            if (unit === "days") onChange({ ...payload, unit });
            // Only days take a time of day.
            else if (unit === "minutes" || unit === "hours")
              onChange({ unit, every: payload.every });
          }}
          placeholder={tInputSelect("placeholder.fallback")}
          options={units.map((unit) => ({
            value: unit,
            title: t(`intervalUnits.${unit}`),
          }))}
        />
      </Field>
      {payload.unit === "days" && (
        <TimeField
          value={payload.time_of_day ?? ""}
          onChange={(time_of_day) => onChange({ ...payload, time_of_day })}
        />
      )}
    </>
  );
}

interface TimeFieldProps {
  value: string;
  onChange: (value: string) => void;
}

function TimeField({ value, onChange }: TimeFieldProps) {
  const t = useTranslations("scheduledTasks.scheduleEditor");
  return (
    <Field label={t("dailyWeekly.atLabel")} width={9}>
      <InputTypeIn
        type="time"
        aria-label={t("dailyWeekly.atLabel")}
        value={value}
        onChange={(e) => onChange(e.target.value)}
        data-testid="daily-weekly-time"
      />
    </Field>
  );
}

interface DayPickerProps {
  days: readonly number[];
  onChange: (days: number[]) => void;
}

function DayPicker({ days, onChange }: DayPickerProps) {
  const t = useTranslations("scheduledTasks.scheduleEditor");
  const selected = new Set(days);
  return (
    <Section width="auto" height="auto" alignItems="start" gap={1}>
      <Text as="p" font="secondary-action" color="text-03">
        {t("dailyWeekly.daysLabel")}
      </Text>
      <Section
        height="auto"
        flexDirection="row"
        justifyContent="start"
        gap={1}
        wrap
        role="group"
        aria-label={t("dailyWeekly.daysLabel")}
      >
        {WEEKDAY_LABELS.map((day) => {
          const on = selected.has(day.value);
          return (
            <SelectButton
              key={day.value}
              size="md"
              state={on ? "selected" : "empty"}
              onClick={() => {
                const next = new Set(selected);
                if (on) next.delete(day.value);
                else next.add(day.value);
                onChange(Array.from(next).sort((a, b) => a - b));
              }}
              data-testid={`weekday-${day.value}`}
              aria-pressed={on}
            >
              {t(`weekdays.${day.key}`)}
            </SelectButton>
          );
        })}
      </Section>
    </Section>
  );
}
