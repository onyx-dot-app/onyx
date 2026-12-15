"use client";

import { memo, useState } from "react";
import { endOfDay, format, isSameDay, startOfDay, subDays } from "date-fns";
import { Calendar } from "@opal/components/calendar/components";
import { Popover } from "@opal/components/popover/components";
import { SelectButton } from "@opal/components/buttons/select-button/components";
import { InputChoiceStrip } from "@opal/components/inputs/input-choice/components";
import { SvgCalendar } from "@opal/icons";
import { useOpalStrings, type OpalStrings } from "@opal/strings";
import type { RichStr } from "@opal/types";
import {
  InputTooltip,
  useInputDisabled,
} from "@opal/components/inputs/disabled";
import { InputLoader } from "@opal/components/inputs/loading";

export const THIRTY_DAYS = "1M";

export type InputDateRangePickerValue = DateRange & {
  selectValue: string;
};

export type DateRange =
  | {
      from: Date;
      to: Date;
    }
  | undefined;

type DraftDateRange =
  | {
      from: Date;
      to?: Date;
    }
  | undefined;

interface DatePreset {
  label: string;
  inclusiveDays: number;
}

const PRESETS: DatePreset[] = [
  { label: "1D", inclusiveDays: 1 },
  { label: "7D", inclusiveDays: 7 },
  { label: "1M", inclusiveDays: 30 },
  { label: "3M", inclusiveDays: 90 },
];

export function rangeForInclusiveDays(
  inclusiveDays: number,
  now = new Date()
): Exclude<DateRange, undefined> {
  const utcToday = new Date(
    now.getUTCFullYear(),
    now.getUTCMonth(),
    now.getUTCDate()
  );
  const to = endOfDay(utcToday);
  return { from: startOfDay(subDays(to, inclusiveDays - 1)), to };
}

function rangeForPreset(preset: DatePreset): Exclude<DateRange, undefined> {
  return rangeForInclusiveDays(preset.inclusiveDays);
}

function rangesMatch(left: DateRange, right: DateRange): boolean {
  return Boolean(
    left?.from &&
    left.to &&
    right?.from &&
    right.to &&
    isSameDay(left.from, right.from) &&
    isSameDay(left.to, right.to)
  );
}

type SelectorSize = "md" | "sm";

// Display labels are looked up per preset so the stable `label` ids used for
// range matching stay untranslated.
function presetDisplayLabel(strings: OpalStrings, preset: DatePreset): string {
  switch (preset.inclusiveDays) {
    case 1:
      return strings.dateRangeOneDay;
    case 7:
      return strings.dateRangeSevenDays;
    case 30:
      return strings.dateRangeOneMonth;
    case 90:
      return strings.dateRangeThreeMonths;
    default:
      return preset.label;
  }
}

/**
 * Inside `InputHorizontal` or `InputVertical`, the row's `disabled` and
 * `disabledTooltip` apply to it too.
 */
export const InputDateRangePicker = memo(function InputDateRangePicker({
  value,
  onValueChange,
  size = "md",
  disabled: disabledProp,
  tooltip,
  loading = false,
}: {
  value: DateRange;
  onValueChange: (value: DateRange) => void;
  size?: SelectorSize;
  /** Disables every preset and the custom-range trigger. */
  disabled?: boolean;
  /** Shown on hover, in any state. A disabled row's reason replaces it. */
  tooltip?: string | RichStr;
  /**
   * Work behind the field is running, such as loading data for the range. A
   * spinner shows at the group's end; the presets stay fully usable.
   */
  loading?: boolean;
}) {
  // A date range filters what is shown, so a read-only page keeps it.
  const disabled = useInputDisabled(disabledProp, true);
  const strings = useOpalStrings();
  const buttonSize = size === "sm" ? "sm" : "md";
  const [isOpen, setIsOpen] = useState(false);
  const [draftRange, setDraftRange] = useState<DraftDateRange>(value);
  const [pendingStart, setPendingStart] = useState<Date>();
  const [hoveredEnd, setHoveredEnd] = useState<Date>();

  const activePreset = PRESETS.find((preset) =>
    rangesMatch(value, rangeForPreset(preset))
  );
  const customActive = !activePreset;
  const hasCustomRange = customActive && !!value;
  const customLabel =
    customActive && value
      ? `${format(
          value.from,
          value.from.getFullYear() === value.to.getFullYear()
            ? "MMM d"
            : "MMM d, y"
        )} – ${format(
          value.to,
          value.from.getFullYear() === value.to.getFullYear()
            ? "MMM d"
            : "MMM d, y"
        )}`
      : strings.dateRangeCustom;

  function selectPreset(preset: DatePreset) {
    const range = rangeForPreset(preset);
    setDraftRange(range);
    setPendingStart(undefined);
    setHoveredEnd(undefined);
    setIsOpen(false);
    onValueChange(range);
  }

  return (
    <InputTooltip tooltip={tooltip}>
      <InputChoiceStrip
        aria-label={strings.dateRange}
        data-testid="admin-date-range-selector"
        aria-busy={loading || undefined}
      >
        {PRESETS.map((preset) => {
          const active = !isOpen && activePreset?.label === preset.label;

          return (
            <SelectButton
              key={preset.label}
              size={buttonSize}
              state={active ? "selected" : "empty"}
              aria-pressed={active}
              disabled={disabled}
              onClick={() => selectPreset(preset)}
            >
              {presetDisplayLabel(strings, preset)}
            </SelectButton>
          );
        })}

        <Popover
          open={isOpen}
          onOpenChange={(open) => {
            setIsOpen(open);
            setPendingStart(undefined);
            setHoveredEnd(undefined);
            setDraftRange(open && customActive ? value : undefined);
          }}
        >
          <Popover.Trigger asChild>
            <SelectButton
              size={buttonSize}
              state={customActive || isOpen ? "selected" : "empty"}
              rightIcon={hasCustomRange ? undefined : SvgCalendar}
              aria-label={
                value
                  ? strings.dateRangeCustomRange(
                      format(value.from, "MMM d, y"),
                      format(value.to, "MMM d, y")
                    )
                  : strings.dateRangeChooseCustom
              }
              aria-pressed={customActive}
              disabled={disabled}
              aria-haspopup="dialog"
              aria-expanded={isOpen}
              data-testid="admin-date-range-selector-button"
            >
              {customLabel}
            </SelectButton>
          </Popover.Trigger>

          <Popover.Content align="end">
            <div className="flex w-full justify-center">
              <Calendar
                mode="range"
                defaultMonth={customActive ? value?.from : undefined}
                selected={draftRange}
                modifiers={
                  pendingStart && hoveredEnd
                    ? {
                        range_preview_start:
                          pendingStart < hoveredEnd ? pendingStart : hoveredEnd,
                        range_preview_middle: {
                          after:
                            pendingStart < hoveredEnd
                              ? pendingStart
                              : hoveredEnd,
                          before:
                            pendingStart < hoveredEnd
                              ? hoveredEnd
                              : pendingStart,
                        },
                        range_preview_end:
                          pendingStart < hoveredEnd ? hoveredEnd : pendingStart,
                      }
                    : undefined
                }
                onDayMouseEnter={(day) => {
                  if (pendingStart) setHoveredEnd(day);
                }}
                onDayClick={(day) => {
                  if (disabled) return;
                  if (!pendingStart) {
                    setDraftRange({ from: day });
                    setPendingStart(day);
                    setHoveredEnd(undefined);
                    return;
                  }

                  const from = startOfDay(
                    day < pendingStart ? day : pendingStart
                  );
                  const to = endOfDay(day < pendingStart ? pendingStart : day);

                  setPendingStart(undefined);
                  setHoveredEnd(undefined);
                  setDraftRange({ from, to });
                  onValueChange({ from, to });
                  setIsOpen(false);
                }}
                numberOfMonths={1}
                disabled={(date) => disabled || date > new Date()}
              />
            </div>
          </Popover.Content>
        </Popover>
        {/* At the group's end; the presets stay usable. */}
        {loading && <InputLoader />}
      </InputChoiceStrip>
    </InputTooltip>
  );
});
