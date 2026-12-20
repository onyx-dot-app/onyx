"use client";

import "@opal/components/inputs/numbers/input-slider/styles.css";
import * as SliderPrimitive from "@radix-ui/react-slider";
import type { RichStr, SizeVariants } from "@opal/types";
import {
  InputTooltip,
  useInputDisabled,
} from "@opal/components/inputs/disabled";

interface InputSliderProps {
  value: number;
  min: number;
  max: number;
  step?: number;
  /** The height of the control: `md` is 28px, `sm` is 16px. The track and
   * the thumb are the same in both. */
  size?: Extract<SizeVariants, "sm" | "md">;
  disabled?: boolean;
  /** Shown on hover, in any state. A disabled row's reason replaces it. */
  tooltip?: string | RichStr;
  /** The thumb's accessible name. A row with `withLabel` does not name it. */
  "aria-label"?: string;
  /** Called on each step of a drag or a key press. */
  onValueChange: (value: number) => void;
  /** Called when a drag ends or a key changes the value: the time to save. */
  onValueCommit?: (value: number) => void;
}

/**
 * A slider for one number in a range. Controlled: pass `value` and
 * `onValueChange`.
 *
 * Inside `InputHorizontal` or `InputVertical`, the row's `disabled` and
 * `disabledTooltip` apply to it too.
 */
function InputSlider({
  value,
  min,
  max,
  step = 1,
  size = "md",
  disabled: disabledProp,
  tooltip,
  "aria-label": ariaLabel,
  onValueChange,
  onValueCommit,
}: InputSliderProps) {
  const disabled = useInputDisabled(disabledProp);
  return (
    <InputTooltip tooltip={tooltip}>
      <SliderPrimitive.Root
        className="opal-slider"
        data-size={size}
        value={[value]}
        min={min}
        max={max}
        step={step}
        disabled={disabled}
        onValueChange={([next]) => next !== undefined && onValueChange(next)}
        onValueCommit={([next]) => next !== undefined && onValueCommit?.(next)}
      >
        <SliderPrimitive.Track className="opal-slider__track">
          <SliderPrimitive.Range className="opal-slider__range" />
        </SliderPrimitive.Track>
        <SliderPrimitive.Thumb
          className="opal-slider__thumb"
          aria-label={ariaLabel}
        />
      </SliderPrimitive.Root>
    </InputTooltip>
  );
}

export { InputSlider, type InputSliderProps };
