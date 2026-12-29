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
import type { SchedulePreview } from "@onyx-ai/shared/api";
import {
  intervalMinutes,
  minimumIntervalArgs,
  scheduleError,
} from "@/lib/scheduledTasks/schedule";
import { useScheduledTaskFormat } from "@/lib/scheduledTasks/hooks";
import { WEEKDAYS } from "@/lib/scheduledTasks/templates";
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
const DEFAULT_TIME = "09:00";
const HOURLY: IntervalPayload = { unit: "hours", every: 1 };

/** The interval that "Custom interval" starts with: 2 hours, or the minimum
 * when that is longer. */
function defaultInterval(minIntervalMinutes: number): IntervalPayload {
  return {
    unit: "hours",
    every: Math.max(2, Math.ceil(minIntervalMinutes / 60)),
  };
}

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

interface ScheduleEditorProps {
  mode: EditorMode;
  payload: EditorPayload;
  onChange: (mode: EditorMode, payload: EditorPayload) => void;
  error?: string | null;
  /** Offer a raw cron expression. */
  allowAdvanced?: boolean;
  /** The IANA time zone of the times in the editor. */
  timeZone: string;
  /** The next runs of the saved schedule, while the user has not changed
   * it: the task decides which run is still pending. A preview counts an
   * interval from now, not from the saved start. Null: the schedule is
   * saved, but its runs are not known, so the editor shows it in words. */
  savedRuns?: string[] | null;
  /** A paused task runs at none of its times until the user resumes it. */
  paused?: boolean;
  /** The server's check of the schedule in the editor (`useSchedulePreview`);
   * null while it is pending or when it failed. */
  preview?: SchedulePreview | null;
  /** The server's shortest time between two runs; 0 means no limit. */
  minIntervalMinutes?: number;
}

export default function ScheduleEditor({
  mode,
  payload,
  onChange,
  error,
  allowAdvanced = false,
  timeZone,
  savedRuns,
  paused = false,
  preview = null,
  minIntervalMinutes = 0,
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
        onChange(
          "interval",
          remembered.current.interval ?? defaultInterval(minIntervalMinutes)
        );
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

  const saved = savedRuns !== undefined;
  // A task saved before a longer minimum interval keeps its rule, so the
  // server can refuse a schedule that the user did not change.
  const shownError = error || preview?.error || null;
  const nextRuns = paused ? null : saved ? savedRuns : preview?.next_runs;
  // The error takes the place of the summary, so the card keeps its height
  // while the user types. The next runs show once the server gives them.
  const status =
    shownError ||
    (nextRuns && nextRuns.length > 0
      ? // An interval counts from the save, so its times hold for a save now.
        t(mode === "interval" && !saved ? "nextRunsIfSavedNow" : "nextRuns", {
          runs: nextRuns
            .map((run) => timeFormat.absolute(run, timeZone))
            .join(" · "),
        })
      : timeFormat.schedule({
          editor_state: { mode, payload },
          // A cron shows in the server's words, or as typed until they come.
          human_readable_schedule:
            "cron" in payload
              ? (preview?.human_readable_schedule ?? payload.cron)
              : "",
        }));
  const StatusIcon = shownError ? SvgAlertTriangle : SvgClock;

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
              (option) =>
                (option !== "cron" || allowAdvanced) &&
                // A stored hourly task keeps its option, so it shows.
                (option !== "hourly" ||
                  frequency === "hourly" ||
                  intervalMinutes(HOURLY) >= minIntervalMinutes)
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
            minIntervalMinutes={minIntervalMinutes}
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
      {frequency === "interval" && minIntervalMinutes > 0 && (
        <Text
          as="p"
          font="secondary-body"
          color="text-03"
          data-testid="interval-minimum"
        >
          {t("interval.minimum", minimumIntervalArgs(minIntervalMinutes))}
        </Text>
      )}
      <Card padding={3} rounding={3} color="background-tint-01">
        <Section
          height="auto"
          flexDirection="row"
          justifyContent="start"
          gap={2}
          role={shownError ? "alert" : undefined}
        >
          <StatusIcon
            size={16}
            className={
              shownError
                ? "shrink-0 text-status-error-05"
                : "shrink-0 text-text-03"
            }
          />
          <Section height="auto" alignItems="start" gap={0}>
            <Text
              as="p"
              font="secondary-body"
              color={shownError ? "status-error-05" : "text-03"}
              data-testid="schedule-summary"
            >
              {status}
            </Text>
            {!shownError && (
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
  minIntervalMinutes: number;
  onChange: (payload: IntervalPayload) => void;
}

function IntervalFields({
  payload,
  minIntervalMinutes,
  onChange,
}: IntervalFieldsProps) {
  const t = useTranslations("scheduledTasks.scheduleEditor");
  const tInputSelect = useTranslations("common.inputSelect");
  // Days take a time of day; the editor offers them only to a task that
  // already has them. Minutes show only while some number of minutes under
  // an hour is allowed, or when the task already counts in minutes.
  const units: IntervalUnit[] = [
    ...(minIntervalMinutes < 60 || payload.unit === "minutes"
      ? (["minutes"] as const)
      : []),
    "hours",
    ...(payload.unit === "days" ? (["days"] as const) : []),
  ];
  const minEvery = Math.max(
    1,
    Math.ceil(
      minIntervalMinutes / intervalMinutes({ unit: payload.unit, every: 1 })
    )
  );
  return (
    <>
      <Field label={t("interval.everyLabel")} width={6}>
        <InputTypeIn
          type="number"
          min={minEvery}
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
              variant="select-heavy"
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
