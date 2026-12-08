"use client";

import { InputContainer } from "@opal/components/inputs/container";
import React from "react";
import type { InputVariants, RichStr } from "@opal/types";
import { Button } from "@opal/components";
import { SvgX } from "@opal/icons";
import {
  SEGMENT_INPUT_PROPS,
  SegmentSeparator,
  makeSegmentChangeHandler,
  makeSegmentKeyDownHandler,
} from "@opal/components/inputs/segmented";
import { useOpalStrings } from "@opal/strings";
import {
  InputTooltip,
  useInputDisabled,
} from "@opal/components/inputs/disabled";

// ---------------------------------------------------------------------------
// Types and segment helpers
// ---------------------------------------------------------------------------

interface TimeValue {
  hours: number;
  minutes: number;
  seconds: number;
}

interface TimeSegments {
  hours: string;
  minutes: string;
  seconds: string;
}

const EMPTY_SEGMENTS: TimeSegments = { hours: "", minutes: "", seconds: "" };

const SEGMENT_LIMITS: Record<keyof TimeSegments, number> = {
  hours: 23,
  minutes: 59,
  seconds: 59,
};

const SEGMENT_PLACEHOLDERS: Record<keyof TimeSegments, string> = {
  hours: "HH",
  minutes: "MM",
  seconds: "SS",
};

function isValidTime(time: TimeValue): boolean {
  return (Object.keys(SEGMENT_LIMITS) as (keyof TimeSegments)[]).every(
    (part) =>
      Number.isInteger(time[part]) &&
      time[part] >= 0 &&
      time[part] <= SEGMENT_LIMITS[part]
  );
}

// Out-of-range controlled values render empty instead of an impossible time.
function toSegments(time: TimeValue | null): TimeSegments {
  if (!time || !isValidTime(time)) return EMPTY_SEGMENTS;
  return {
    hours: String(time.hours).padStart(2, "0"),
    minutes: String(time.minutes).padStart(2, "0"),
    seconds: String(time.seconds).padStart(2, "0"),
  };
}

function parseSegments(
  segments: TimeSegments,
  showSeconds: boolean
): TimeValue | null {
  const { hours, minutes } = segments;
  // Hidden seconds parse as zero so HH:MM commits still produce a value.
  const seconds = showSeconds ? segments.seconds : "00";
  if (!hours || !minutes || !seconds) return null;
  const time = {
    hours: Number(hours),
    minutes: Number(minutes),
    seconds: Number(seconds),
  };
  return isValidTime(time) ? time : null;
}

// Equality at the editable granularity: with seconds hidden they are not
// compared, so an editless tab-through never fires a zeroing onChange.
function sameCommitted(
  a: TimeValue,
  b: TimeValue,
  showSeconds: boolean
): boolean {
  return (
    a.hours === b.hours &&
    a.minutes === b.minutes &&
    (!showSeconds || a.seconds === b.seconds)
  );
}

// ---------------------------------------------------------------------------
// InputTime
// ---------------------------------------------------------------------------

interface InputTimeProps {
  /** Selected time (24-hour), or null when empty. */
  value: TimeValue | null;

  /** Fires with the committed time, or null when cleared. */
  onChange: (time: TimeValue | null) => void;

  /** Error chrome. */
  error?: boolean;
  disabled?: boolean;

  /** Shown on hover, in any state. A disabled row's reason replaces it. */
  tooltip?: string | RichStr;

  /** Shows a clear action while a value is set and the field is enabled. */
  clearable?: boolean;

  /**
   * Shows the seconds segment. When hidden, committed values carry zero
   * seconds.
   * @default true
   */
  showSeconds?: boolean;

  /** Applied to the hours segment so a `<label htmlFor>` can target the field. */
  id?: string;
}

/**
 * InputTime (Figma Input/Time): segmented 24-hour HH:MM:SS field on the
 * shared .opal-input chrome. Typing commits on blur or Enter once the
 * segments form a valid time, invalid drafts revert to the committed value.
 *
 * Inside `InputHorizontal` or `InputVertical`, the row's `disabled` and
 * `disabledTooltip` apply to it too.
 */
function InputTime({
  value,
  onChange,
  error,
  disabled: disabledProp,
  tooltip,
  clearable,
  showSeconds = true,
  id,
}: InputTimeProps) {
  const disabled = useInputDisabled(disabledProp);
  const variant: InputVariants = disabled
    ? "disabled"
    : error
      ? "error"
      : "primary";

  const [segments, setSegments] = React.useState<TimeSegments>(() =>
    toSegments(value)
  );
  const strings = useOpalStrings();

  const hoursRef = React.useRef<HTMLInputElement>(null);
  const minutesRef = React.useRef<HTMLInputElement>(null);
  const secondsRef = React.useRef<HTMLInputElement>(null);
  const segmentRefs = {
    hours: hoursRef,
    minutes: minutesRef,
    seconds: secondsRef,
  };

  const segmentParts = showSeconds
    ? (["hours", "minutes", "seconds"] as const)
    : (["hours", "minutes"] as const);

  const valueKey = value
    ? `${value.hours}:${value.minutes}:${value.seconds}`
    : null;
  // Key on the field triple, not object identity, so parent re-renders
  // that recreate an equal value don't clobber in-progress typing. The
  // string form keeps distinct triples distinct (a second count would
  // collapse 01:00:00 and 00:60:00).
  const [syncedKey, setSyncedKey] = React.useState(valueKey);
  if (valueKey !== syncedKey) {
    setSyncedKey(valueKey);
    setSegments(toSegments(value));
  }

  function commit(next: TimeSegments) {
    const parsed = parseSegments(next, showSeconds);
    if (parsed) {
      if (value == null || !sameCommitted(parsed, value, showSeconds)) {
        onChange(parsed);
      } else {
        setSegments(toSegments(value));
      }
    } else {
      setSegments(toSegments(value));
    }
  }

  const handleSegmentChange = makeSegmentChangeHandler(setSegments);
  const handleSegmentKeyDown = makeSegmentKeyDownHandler(segments, commit);

  // Commit when focus leaves the whole field, not on intra-field tabbing.
  const separator = <SegmentSeparator>:</SegmentSeparator>;

  return (
    <InputTooltip tooltip={tooltip}>
      <div className="opal-input-segmented-root">
        <InputContainer
          className="opal-input-segmented"
          variant={variant}
          onFieldBlur={() => commit(segments)}
        >
          <div
            className="opal-input-segmented-content"
            role="group"
            aria-label={strings.time}
          >
            {segmentParts.map((part, i) => (
              <React.Fragment key={part}>
                {i > 0 && separator}
                {/* raw-ok: segmented numeric fields have no Opal input primitive. The field chrome is the surrounding .opal-input. */}
                <input
                  {...SEGMENT_INPUT_PROPS}
                  disabled={disabled}
                  ref={segmentRefs[part]}
                  id={part === "hours" ? id : undefined}
                  // With an id, the field's <label> names the hours segment; an
                  // aria-label would override that name.
                  aria-label={
                    part === "hours" && id !== undefined
                      ? undefined
                      : strings[part]
                  }
                  placeholder={SEGMENT_PLACEHOLDERS[part]}
                  maxLength={2}
                  value={segments[part]}
                  onChange={(e) =>
                    handleSegmentChange(
                      part,
                      2,
                      i < segmentParts.length - 1
                        ? segmentRefs[segmentParts[i + 1]!]
                        : null
                    )(e)
                  }
                  onKeyDown={(e) =>
                    handleSegmentKeyDown(
                      part,
                      i > 0 ? segmentRefs[segmentParts[i - 1]!] : null,
                      i < segmentParts.length - 1
                        ? segmentRefs[segmentParts[i + 1]!]
                        : null
                    )(e)
                  }
                />
              </React.Fragment>
            ))}
          </div>

          {clearable && value && !disabled && (
            <div
              role="presentation"
              className="opal-input-segmented-actions"
              // Escape on an action returns focus to the field's first segment.
              onKeyDown={(event) => {
                if (event.key === "Escape") hoursRef.current?.focus();
              }}
            >
              <Button
                icon={SvgX}
                prominence="tertiary"
                size="sm"
                tooltip={strings.clear}
                aria-label={strings.clear}
                onClick={() => onChange(null)}
              />
            </div>
          )}
        </InputContainer>
      </div>
    </InputTooltip>
  );
}

export { InputTime, type InputTimeProps, type TimeValue };
