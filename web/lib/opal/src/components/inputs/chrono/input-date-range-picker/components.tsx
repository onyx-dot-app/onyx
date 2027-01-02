"use client";

import { memo, useRef, useState } from "react";
import { endOfDay, format, isSameDay, startOfDay, subDays } from "date-fns";
import { Calendar } from "@opal/components/calendar/components";
import { Popover } from "@opal/components/popover/components";
import {
  InputChoice,
  type InputChoiceOption,
} from "@opal/components/inputs/input-choice/components";
import { SvgCalendar } from "@opal/icons";
import { useOpalStrings, type OpalStrings } from "@opal/strings";
import type { RichStr } from "@opal/types";
import {
  InputTooltip,
  useInputDisabled,
} from "@opal/components/inputs/disabled";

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

/** The value of the option that opens the calendar. */
const CUSTOM = "custom";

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
  const anchorRef = useRef<HTMLSpanElement>(null);
  const interactedOutside = useRef(false);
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

  const options: InputChoiceOption<string>[] = [
    ...PRESETS.map((preset) => ({
      value: preset.label,
      label: presetDisplayLabel(strings, preset),
    })),
    {
      value: CUSTOM,
      label: customLabel,
      rightIcon: hasCustomRange ? undefined : SvgCalendar,
      ariaLabel: value
        ? strings.dateRangeCustomRange(
            format(value.from, "MMM d, y"),
            format(value.to, "MMM d, y")
          )
        : strings.dateRangeChooseCustom,
      "aria-haspopup": "dialog",
      "aria-expanded": isOpen,
      "data-testid": "admin-date-range-selector-button",
    },
  ];

  function setOpen(open: boolean) {
    if (open) interactedOutside.current = false;
    setIsOpen(open);
    setPendingStart(undefined);
    setHoveredEnd(undefined);
    setDraftRange(open && customActive ? value : undefined);
  }

  return (
    <Popover open={isOpen} onOpenChange={setOpen}>
      <InputTooltip tooltip={tooltip}>
        <Popover.Anchor asChild>
          <span ref={anchorRef} className="inline-flex max-w-full">
            <InputChoice
              label={strings.dateRange}
              data-testid="admin-date-range-selector"
              size={size}
              disabled={disabledProp}
              readingAid
              loading={loading}
              options={options}
              value={isOpen ? CUSTOM : (activePreset?.label ?? CUSTOM)}
              onValueChange={(next) => {
                if (next === CUSTOM) {
                  setOpen(!isOpen);
                  return;
                }
                const preset = PRESETS.find((item) => item.label === next);
                if (preset) selectPreset(preset);
              }}
            />
          </span>
        </Popover.Anchor>
      </InputTooltip>

      <Popover.Content
        align="end"
        // With no popover trigger, focus goes back to the custom option
        // by hand. A click outside keeps the focus that it gave.
        onCloseAutoFocus={(event) => {
          event.preventDefault();
          // A click on the strip also keeps its focus.
          if (
            interactedOutside.current ||
            anchorRef.current?.contains(document.activeElement)
          )
            return;
          anchorRef.current
            ?.querySelector<HTMLElement>(
              `[data-choice-value="${CUSTOM}"] .interactive`
            )
            ?.focus();
        }}
        // A click on the strip is the strip's to handle: the custom option
        // closes the calendar, and a preset selects its range.
        onInteractOutside={(event) => {
          if (
            event.target instanceof Node &&
            anchorRef.current?.contains(event.target)
          ) {
            event.preventDefault();
            return;
          }
          interactedOutside.current = true;
        }}
      >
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
                        pendingStart < hoveredEnd ? pendingStart : hoveredEnd,
                      before:
                        pendingStart < hoveredEnd ? hoveredEnd : pendingStart,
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

              const from = startOfDay(day < pendingStart ? day : pendingStart);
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
  );
});
