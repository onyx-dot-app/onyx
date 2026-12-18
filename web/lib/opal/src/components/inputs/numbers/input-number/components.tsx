"use client";

import * as React from "react";
import { InputContainer } from "@opal/components/inputs/container";
import "@opal/components/inputs/numbers/input-number/styles.css";
import { cn } from "@opal/utils";
import { Button } from "@opal/components/buttons/button/components";
import { Text } from "@opal/components";
import { Interactive } from "@opal/core";
import { SvgChevronUp, SvgChevronDown, SvgRevert } from "@opal/icons";
import type { RichStr } from "@opal/types";
import {
  InputTooltip,
  useInputDisabled,
} from "@opal/components/inputs/disabled";
import { InputLoader } from "@opal/components/inputs/loading";

type InputNumberVariant =
  | "primary"
  | "internal"
  | "error"
  | "disabled"
  | "readOnly";

// Inner text colour per variant; the wrapper chrome is the shared .opal-input.
// The font and the placeholder style are the same in every variant, so the
// field keeps its height when it turns to the error state.
const INNER_CLASSES: Record<InputNumberVariant, string | null> = {
  primary: "text-text-04",
  internal: "text-text-04",
  error: "text-text-04",
  disabled: "text-text-01",
  readOnly: "text-text-01",
};

/**
 * InputNumber Component
 *
 * A number input with increment/decrement stepper buttons and optional reset.
 *
 * @example
 * ```tsx
 * // Basic usage
 * <InputNumber
 *   value={count}
 *   onChange={setCount}
 *   min={0}
 *   max={100}
 * />
 *
 * // With reset button
 * <InputNumber
 *   value={count}
 *   onChange={setCount}
 *   defaultValue={10}
 *   showReset
 * />
 *
 * // With step
 * <InputNumber
 *   value={count}
 *   onChange={setCount}
 *   step={5}
 * />
 * ```
 *
 * Inside `InputHorizontal` or `InputVertical`, the row's `disabled` and
 * `disabledTooltip` apply to it too.
 */
export interface InputNumberProps {
  value: number | null;
  onChange: (value: number | null) => void;
  /** Called with the settled value: on blur, and on a stepper or reset click. Not called per keystroke. */
  onCommit?: (value: number | null) => void;
  min?: number;
  max?: number;
  step?: number;
  decimalPlaces?: number;
  defaultValue?: number;
  showReset?: boolean;
  variant?: InputNumberVariant;
  disabled?: boolean;
  /** Shown on hover, in any state. A disabled row's reason replaces it. */
  tooltip?: string | RichStr;
  /**
   * Work behind the field is running, such as saving its value. A spinner
   * shows; the field stays fully usable and keeps its normal look.
   */
  loading?: boolean;
  placeholder?: string;
  /** Unit text shown after the value, inside the field (e.g. "minutes"). */
  suffix?: string;
  /** Muted text right against the value, like the "K" of "100K". Hidden while the field is empty. */
  valueSuffix?: string | RichStr;
  /** Applied to the input so a `<label htmlFor>` can target it. */
  id?: string;
  /** Whether leaving the field blank commits `null`. When false, a blank field settles to `defaultValue`, or gets its value back if there is none. */
  allowEmpty?: boolean;
  /** With `allowEmpty`, report `null` as soon as the field is cleared, not on
   *  blur. For a field another control reacts to while the user types. */
  nullOnClear?: boolean;
  /** A plain type-in field: no stepper buttons, the value in mono and the unit in `text-02`. */
  plain?: boolean;
}

/**
 * The text to show for `value`. Text that already reads as `value` stays as
 * typed: `String(value)` would show a long number in exponent form or
 * rounded ("1e+35" for 35 nines).
 */
function textFor(value: number | null, typed: string): string {
  if (value === null) return "";
  return typed.trim() !== "" && Number(typed) === value ? typed : String(value);
}

export default function InputNumber({
  value,
  onChange,
  onCommit,
  min,
  max,
  step = 1,
  decimalPlaces = 0,
  defaultValue,
  showReset = false,
  variant: variantProp = "primary",
  disabled = false,
  tooltip,
  loading = false,
  placeholder,
  suffix,
  valueSuffix,
  id,
  allowEmpty = true,
  nullOnClear = false,
  plain = false,
}: InputNumberProps) {
  const variant: InputNumberVariant = useInputDisabled(false)
    ? "disabled"
    : variantProp;
  const inputRef = React.useRef<HTMLInputElement | null>(null);
  const [inputValue, setInputValue] = React.useState(
    value === null ? "" : String(value)
  );
  const isDisabled = disabled || variant === "disabled";
  // A negative lower bound lets the value start with a minus sign. A lone
  // "-" is a value still being typed, so it never reaches onChange.
  const allowsNegative: boolean = min !== undefined && min < 0;
  const inputPattern: string =
    (allowsNegative ? "-?" : "") +
    (decimalPlaces === 0 ? "[0-9]*" : `[0-9]*[.]?[0-9]{0,${decimalPlaces}}`);

  React.useEffect(() => {
    setInputValue((typed) => textFor(value, typed));
  }, [value]);

  const effectiveValue = value ?? 0;
  const canIncrement = max === undefined || effectiveValue < max;
  const canDecrement =
    value !== null && (min === undefined || effectiveValue > min);
  const canReset =
    showReset && defaultValue !== undefined && value !== defaultValue;
  const normalizePrecision = (newValue: number) =>
    Number(newValue.toFixed(decimalPlaces));

  // A typed value is not clamped until it settles, so a step from it can still
  // be out of range; clamp to both bounds.
  const clampToBounds = (n: number) =>
    Math.min(max ?? Infinity, Math.max(min ?? -Infinity, n));

  const handleIncrement = () => {
    if (canIncrement) {
      const next = clampToBounds(normalizePrecision(effectiveValue + step));
      onChange(next);
      onCommit?.(next);
    }
  };

  const handleDecrement = () => {
    if (canDecrement) {
      const next = clampToBounds(normalizePrecision(effectiveValue - step));
      onChange(next);
      onCommit?.(next);
    }
  };

  const handleReset = () => {
    if (defaultValue !== undefined) {
      onChange(defaultValue);
      onCommit?.(defaultValue);
    }
  };

  // Whether the text was typed into since the field took focus. Settling
  // clamps only a typed value, so a stored value outside the bounds stays as is.
  const typedRef = React.useRef(false);

  const settle = () => {
    const typed: boolean = typedRef.current;
    typedRef.current = false;
    let settled: number | null = value;
    if (inputValue.trim() === "" && !allowEmpty && defaultValue !== undefined) {
      settled = defaultValue;
      onChange(defaultValue);
      setInputValue(String(defaultValue));
    } else if (inputValue.trim() === "" && !allowEmpty) {
      setInputValue(value === null ? "" : String(value));
    } else if (inputValue.trim() === "") {
      // Kept as null so the placeholder shows.
      settled = null;
      onChange(null);
    } else if (typed && value !== null && min !== undefined && value < min) {
      // Typing is free; leaving the field clamps to the nearest bound.
      settled = min;
      onChange(min);
      setInputValue(String(min));
    } else if (typed && value !== null && max !== undefined && value > max) {
      settled = max;
      onChange(max);
      setInputValue(String(max));
    } else {
      setInputValue((typed) => textFor(value, typed));
    }
    onCommit?.(settled);
  };

  const handleKeyDown = (e: React.KeyboardEvent<HTMLInputElement>) => {
    if (e.key !== "Enter" || e.nativeEvent.isComposing || e.keyCode === 229) {
      return;
    }
    // Settle in place; an enclosing form must not submit the unclamped value.
    e.preventDefault();
    settle();
  };

  const handleInputChange = (e: React.ChangeEvent<HTMLInputElement>) => {
    const rawValue = e.target.value;

    if (rawValue !== "" && !new RegExp(`^${inputPattern}$`).test(rawValue)) {
      return;
    }

    setInputValue(rawValue);
    typedRef.current = true;

    // Allow empty input while typing (fallback applied on blur)
    if (rawValue === "") {
      if (allowEmpty && nullOnClear) onChange(null);
      return;
    }

    const val = Number(rawValue);
    if (!Number.isFinite(val)) {
      return;
    }
    // Typed values are not clamped while typing, so a partial value (the "0"
    // of "0.5") or a long one is kept as typed; blur clamps to the bounds.
    onChange(val);
  };

  const valueFont = plain ? "font-main-ui-mono" : "font-main-ui-body";
  const valueSuffixId = React.useId();
  const input = (
    <input
      ref={inputRef}
      id={id}
      type="text"
      inputMode={
        allowsNegative ? undefined : decimalPlaces === 0 ? "numeric" : "decimal"
      }
      pattern={inputPattern}
      disabled={isDisabled}
      value={inputValue}
      placeholder={placeholder}
      // The default size (20 characters) would set the sizer's minimum width.
      size={valueSuffix ? 1 : undefined}
      aria-describedby={
        valueSuffix && inputValue !== "" ? valueSuffixId : undefined
      }
      aria-invalid={variant === "error" || undefined}
      onChange={handleInputChange}
      onBlur={settle}
      onKeyDown={handleKeyDown}
      className={cn(
        "w-full h-6 bg-transparent py-0.5 ps-0.5 focus:outline-hidden disabled:cursor-not-allowed placeholder:!font-main-ui-muted placeholder:text-text-02",
        valueSuffix ? "pe-0" : "pe-0.5",
        valueFont,
        INNER_CLASSES[variant]
      )}
    />
  );

  return (
    // Pointer convenience only — this forwards a click to the input, which is
    // already keyboard reachable.
    <InputTooltip tooltip={tooltip}>
      <InputContainer
        aria-busy={loading || undefined}
        variant={variant}
        focusTarget={() => inputRef.current}
      >
        {valueSuffix ? (
          <span className="opal-input-number-value">
            {/* The input grows with its text, so the suffix follows the value. */}
            <span
              className={cn("opal-input-number-sizer", valueFont)}
              data-value={inputValue || placeholder || ""}
            >
              {input}
            </span>
            {inputValue !== "" && (
              <span
                id={valueSuffixId}
                className="opal-input-number-value-suffix"
              >
                <Text
                  font={plain ? "main-ui-mono" : "main-ui-body"}
                  color={isDisabled ? "text-01" : "text-02"}
                >
                  {valueSuffix}
                </Text>
              </span>
            )}
          </span>
        ) : (
          input
        )}

        {/* Before the field's own controls; the field stays usable. */}
        {loading && <InputLoader />}
        <div
          role="presentation"
          className="flex flex-row items-center gap-1"
          onMouseDown={(e) => e.preventDefault()}
        >
          {suffix && (
            <Text
              font="main-ui-muted"
              color={isDisabled ? "text-01" : "text-02"}
            >
              {suffix}
            </Text>
          )}
          {showReset && (
            <Button
              disabled={!canReset || isDisabled}
              icon={SvgRevert}
              onClick={handleReset}
              prominence="tertiary"
              size="sm"
            />
          )}
          {!plain && (
            // The two steppers share the text line's height (1.5rem), so the
            // field stays as tall as the other inputs. Each arrow moves 0.5px
            // toward the other, so the chevrons sit 8px apart.
            <div className="flex flex-col h-6">
              <div className="flex flex-1 items-end justify-center translate-y-[0.5px]">
                <Interactive.Stateless
                  prominence="tertiary"
                  disabled={!canIncrement || isDisabled}
                  onClick={handleIncrement}
                >
                  <Interactive.Container type="button" size="fit" rounding={1}>
                    <SvgChevronUp
                      size={12}
                      className="interactive-foreground-icon"
                    />
                  </Interactive.Container>
                </Interactive.Stateless>
              </div>
              <div className="flex flex-1 items-start justify-center -translate-y-[0.5px]">
                <Interactive.Stateless
                  prominence="tertiary"
                  disabled={!canDecrement || isDisabled}
                  onClick={handleDecrement}
                >
                  <Interactive.Container type="button" size="fit" rounding={1}>
                    <SvgChevronDown
                      size={12}
                      className="interactive-foreground-icon"
                    />
                  </Interactive.Container>
                </Interactive.Stateless>
              </div>
            </div>
          )}
        </div>
      </InputContainer>
    </InputTooltip>
  );
}
