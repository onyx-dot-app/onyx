"use client";

import "@opal/components/inputs/numbers/input-slider/styles.css";
import * as SliderPrimitive from "@radix-ui/react-slider";
import type { RichStr } from "@opal/types";
import { Text } from "@opal/components/text/components";
import { Tooltip } from "@opal/components/tooltip/components";
import {
  InputTooltip,
  useInputDisabled,
} from "@opal/components/inputs/disabled";

interface InputSliderOption<T extends string | number> {
  value: T;
  /** Shown under the option's stop, and read as the slider's value. */
  label: string;
  /** The thumb cannot stop here; it takes the nearest option that it can. */
  disabled?: boolean;
  /** Shown on the label, e.g. why the option is disabled. */
  tooltip?: string | RichStr;
}

interface InputSliderBaseProps {
  disabled?: boolean;
  /** Shown on hover, in any state. A disabled row's reason replaces it. */
  tooltip?: string | RichStr;
  /** The thumb's accessible name. A row with `withLabel` does not name it. */
  "aria-label"?: string;
  /**
   * No row of labels under the track, for a slider between two buttons or
   * beside its own readout. The slider is then the 20px control alone.
   */
  hideLabels?: boolean;
}

/** A number anywhere in a range, such as a temperature or a zoom. */
interface InputSliderContinuousProps extends InputSliderBaseProps {
  options?: never;
  value: number;
  min: number;
  max: number;
  /** The distance between two values. @default 1 */
  step?: number;
  /**
   * Names for places on the range, spread evenly from `min` to `max`, e.g.
   * "Start", "Middle", "Full". The one nearest the value is highlighted.
   * Default: the value alone, under the thumb.
   */
  labels?: string[];
  /**
   * The text of a number under the track. Default: as many decimal places
   * as `step` has.
   */
  formatValue?: (value: number) => string;
  /** Called on each step of a drag or a key press. */
  onValueChange: (value: number) => void;
  /** Called when a drag ends or a key changes the value: the time to save. */
  onValueCommit?: (value: number) => void;
}

/** One of a few ordered values, such as 1, 2, 3 or small, medium, large. */
interface InputSliderDiscreteProps<
  T extends string | number,
> extends InputSliderBaseProps {
  /** The values, in order. Each one is a stop of the slider. */
  options: InputSliderOption<T>[];
  value: T;
  min?: never;
  max?: never;
  step?: never;
  labels?: never;
  formatValue?: never;
  onValueChange: (value: T) => void;
  onValueCommit?: (value: T) => void;
}

type InputSliderProps<T extends string | number = number> =
  | InputSliderContinuousProps
  | InputSliderDiscreteProps<T>;

interface SliderLabel {
  text: string;
  /** Its place on the track, from 0 (the start) to 1 (the end). */
  at: number;
  /** The value of a continuous slider: its centre is the thumb's centre. */
  underThumb?: boolean;
  current: boolean;
  disabled?: boolean;
  tooltip?: string | RichStr;
}

/** The decimal places of `step`: 0.25 has two. */
function decimalPlaces(step: number): number {
  const [, decimals = ""] = String(step).split(".");
  return decimals.length;
}

/**
 * The enabled option that a move from `from` to `to` lands on, or -1 for
 * none. A disabled `to` is passed in the direction of the move, so an arrow
 * key steps over it. With no enabled option past it, the move stops at the
 * enabled option nearest to `to` on the way back to `from`.
 */
function enabledStop(
  options: InputSliderOption<string | number>[],
  from: number,
  to: number
): number {
  const step = to >= from ? 1 : -1;
  const enabled = (at: number) => {
    const option = options[at];
    return option !== undefined && !option.disabled;
  };
  for (let at = to; at >= 0 && at < options.length; at += step) {
    if (enabled(at)) return at;
  }
  for (let at = to - step; at !== from - step; at -= step) {
    if (enabled(at)) return at;
  }
  return -1;
}

/**
 * A slider: a 20px control over a 16px row with the chosen value, 36px in all. Controlled:
 * pass `value` and `onValueChange`.
 *
 * - **Continuous**: `min`, `max` and `step` give a number in a range, e.g.
 *   0 to 10 in steps of 0.01. The value shows under the thumb.
 * - **Discrete**: `options` gives a few ordered values, one per stop, e.g.
 *   1, 2, 3 or small, medium, large. Each label shows under its stop.
 *
 * Inside `InputHorizontal` or `InputVertical`, the row's `disabled` and
 * `disabledTooltip` apply to it too.
 */
function InputSlider<T extends string | number = number>(
  props: InputSliderProps<T>
) {
  const disabled = useInputDisabled(props.disabled);

  // Initialised, not just declared: the React Compiler's memo cache reads
  // `range.max`/`range.min` before the branches below assign `range`, so an
  // uninitialised `let` throws on a re-render with unchanged props (#20493).
  // Both branches overwrite every value here.
  let range: { min: number; max: number; step: number; value: number } = {
    min: 0,
    max: 0,
    step: 1,
    value: 0,
  };
  let labels: SliderLabel[] | undefined;
  let valueText: string | undefined;
  let change: (value: number) => void = () => {};
  let commit: (value: number) => void = () => {};

  if (props.options) {
    const { options, onValueChange, onValueCommit } = props;
    const index = Math.max(
      0,
      options.findIndex((option) => option.value === props.value)
    );
    range = {
      min: 0,
      max: Math.max(options.length - 1, 0),
      step: 1,
      value: index,
    };
    valueText = options[index]?.label;
    if (!props.hideLabels) {
      const last = Math.max(options.length - 1, 1);
      labels = options.map((option, at) => ({
        text: option.label,
        at: at / last,
        current: at === index,
        disabled: option.disabled,
        tooltip: option.tooltip,
      }));
    }
    const pick = (next: number) => options[enabledStop(options, index, next)];
    change = (next) => {
      const option = pick(next);
      if (option && option.value !== props.value) onValueChange(option.value);
    };
    commit = (next) => {
      const option = pick(next);
      if (option) onValueCommit?.(option.value);
    };
  } else {
    const { min, max, step = 1, value } = props;
    range = { min, max, step, value };
    const places = decimalPlaces(step);
    const fraction =
      max > min ? Math.min(Math.max((value - min) / (max - min), 0), 1) : 0;
    const format =
      props.formatValue ?? ((number: number) => number.toFixed(places));
    valueText = format(value);
    if (props.hideLabels) {
      labels = undefined;
    } else if (props.labels && props.labels.length > 0) {
      const last = props.labels.length - 1;
      const nearest = Math.round(fraction * last);
      labels = props.labels.map((text, at) => ({
        text,
        at: last > 0 ? at / last : 0,
        current: at === nearest,
      }));
    } else {
      // The value alone, under the thumb. The ends of the range have no
      // labels: the value would run into them.
      labels = [
        { text: valueText, at: fraction, current: true, underThumb: true },
      ];
    }
    change = props.onValueChange;
    commit = (next) => props.onValueCommit?.(next);
  }

  return (
    <InputTooltip tooltip={props.tooltip}>
      <div className="opal-slider" data-disabled={disabled ? "" : undefined}>
        <SliderPrimitive.Root
          className="opal-slider__control"
          value={[range.value]}
          min={range.min}
          max={range.max}
          step={range.step}
          disabled={disabled}
          onValueChange={([next]) => next !== undefined && change(next)}
          onValueCommit={([next]) => next !== undefined && commit(next)}
        >
          <SliderPrimitive.Track className="opal-slider__track">
            <SliderPrimitive.Range className="opal-slider__range" />
          </SliderPrimitive.Track>
          <SliderPrimitive.Thumb
            className="opal-slider__thumb"
            aria-label={props["aria-label"]}
            // Radix marks only the root disabled, not the slider role.
            aria-disabled={disabled || undefined}
            aria-valuetext={valueText}
          />
        </SliderPrimitive.Root>
        {labels && (
          // The thumb reads the value; the labels are for the eye.
          <div className="opal-slider__labels" aria-hidden>
            {labels.map((label, at) => (
              <div
                key={at}
                className="opal-slider__label"
                data-under-thumb={label.underThumb ? "" : undefined}
                style={{ "--opal-slider-at": label.at } as React.CSSProperties}
              >
                <Tooltip tooltip={label.tooltip} side="top">
                  <Text
                    font="secondary-body"
                    color={
                      disabled
                        ? label.current
                          ? "text-02"
                          : "text-01"
                        : label.disabled
                          ? "text-01"
                          : label.current
                            ? "text-03"
                            : "text-02"
                    }
                    wordWrap="whitespace-nowrap"
                  >
                    {label.text}
                  </Text>
                </Tooltip>
              </div>
            ))}
          </div>
        )}
      </div>
    </InputTooltip>
  );
}

export {
  InputSlider,
  type InputSliderProps,
  type InputSliderContinuousProps,
  type InputSliderDiscreteProps,
  type InputSliderOption,
};
