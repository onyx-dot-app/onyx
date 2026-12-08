"use client";

import "@opal/components/inputs/booleans/input-checkbox/styles.css";
import React, { useEffect, useRef, useState } from "react";
import { SvgCheck, SvgMinus } from "@opal/icons";
import type { InteractiveStatelessInteraction } from "@opal/core";
import type { RichStr, WithoutStyles } from "@opal/types";
import {
  InputTooltip,
  useInputDisabled,
} from "@opal/components/inputs/disabled";
import { useAncestorDims } from "@opal/core/disabled/context";
import { InputLoader } from "@opal/components/inputs/loading";

type CheckboxState = "unchecked" | "checked" | "indeterminate";

/**
 * Custom checkbox built on a dual-element pattern:
 *
 * 1. Hidden `<input type="checkbox">` — form state, native validation,
 *    indeterminate property.
 * 2. Visible `<div role="checkbox">` — custom styling via `data-state` and
 *    `data-disabled` attributes, keyboard interaction.
 *
 * All visual states are driven by CSS in `styles.css`.
 *
 * Inside `InputHorizontal` or `InputVertical`, the row's `disabled` and
 * `disabledTooltip` apply to it too.
 */
type InputCheckboxProps = WithoutStyles<
  Omit<React.ComponentPropsWithoutRef<"input">, "type" | "size">
> & {
  checked?: boolean;
  defaultChecked?: boolean;
  onCheckedChange?: (checked: boolean) => void;
  indeterminate?: boolean;
  /** Shown on hover, in any state. A disabled row's reason replaces it. */
  tooltip?: string | RichStr;
  /**
   * Work behind the control is running, such as saving its value. A spinner
   * shows on its start side; the control stays fully usable and keeps its
   * normal look.
   */
  loading?: boolean;
  /** Keeps a disabled checkbox in the tab order, so focus can show and read
   * why it is disabled. It still does not toggle. */
  focusableWhenDisabled?: boolean;
  /** Shows the hover look without the pointer, such as for a checkbox in
   * selected text. */
  interaction?: Extract<InteractiveStatelessInteraction, "rest" | "hover">;
  /** Ref to the hidden `<input>`. */
  ref?: React.Ref<HTMLInputElement>;
};
function InputCheckbox({
  checked: controlledChecked,
  defaultChecked,
  onCheckedChange,
  indeterminate = false,
  disabled: disabledProp,
  focusableWhenDisabled = false,
  interaction = "rest",
  tooltip,
  loading = false,
  onChange,
  id,
  name,
  "aria-label": ariaLabel,
  "aria-labelledby": ariaLabelledby,
  "aria-describedby": ariaDescribedby,
  ref,
  ...props
}: InputCheckboxProps) {
  const ancestorDims = useAncestorDims();
  const disabled = useInputDisabled(disabledProp);
  const [uncontrolledChecked, setUncontrolledChecked] = useState(
    defaultChecked ?? false
  );
  const inputRef = useRef<HTMLInputElement>(null);
  const wrappedByTooltip = tooltip != null;

  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- hands the mounted DOM input to the caller and releases it on cleanup
  useEffect(() => {
    if (typeof ref === "function") {
      const cleanup = ref(inputRef.current);
      return typeof cleanup === "function"
        ? cleanup
        : () => {
            ref(null);
          };
    }
    if (ref) {
      ref.current = inputRef.current;
      return () => {
        ref.current = null;
      };
    }
  }, [ref, wrappedByTooltip]);

  const isControlled = controlledChecked !== undefined;
  const checked = isControlled ? controlledChecked : uncontrolledChecked;

  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- sets the DOM input's indeterminate property
  useEffect(() => {
    if (inputRef.current) {
      inputRef.current.indeterminate = indeterminate;
    }
  }, [indeterminate, wrappedByTooltip]);

  function handleChange(event: React.ChangeEvent<HTMLInputElement>) {
    if (disabled) return;

    const newChecked = event.target.checked;

    if (!isControlled) setUncontrolledChecked(newChecked);
    onChange?.(event);
    onCheckedChange?.(newChecked);
  }

  const state: CheckboxState = indeterminate
    ? "indeterminate"
    : checked
      ? "checked"
      : "unchecked";

  return (
    <InputTooltip tooltip={tooltip}>
      <div className="opal-checkbox" aria-busy={loading || undefined}>
        {/* On the start side: at the end of a row, the checkbox does not move. */}
        {loading && <InputLoader />}
        <input
          ref={inputRef}
          id={id}
          type="checkbox"
          aria-hidden="true"
          tabIndex={-1}
          className="opal-checkbox-input"
          checked={checked}
          disabled={disabled}
          onChange={handleChange}
          name={name}
          {...props}
        />
        <div
          role="checkbox"
          aria-checked={indeterminate ? "mixed" : checked}
          aria-label={ariaLabel}
          aria-labelledby={ariaLabelledby}
          aria-describedby={ariaDescribedby}
          aria-disabled={disabled || undefined}
          tabIndex={disabled && !focusableWhenDisabled ? -1 : 0}
          data-state={state}
          data-interaction={interaction !== "rest" ? interaction : undefined}
          data-disabled={(disabled && !ancestorDims) || undefined}
          className="opal-checkbox-surface"
          onClick={(e) => {
            if (!disabled && inputRef.current) {
              inputRef.current.click();
              e.preventDefault();
            }
          }}
          onKeyDown={(e) => {
            if (e.key !== " " && e.key !== "Enter") return;
            // A focused checkbox owns both keys, so Space never scrolls the
            // page, even while the checkbox is disabled.
            e.preventDefault();
            if (!disabled) inputRef.current?.click();
          }}
        >
          {(checked || indeterminate) && (
            <div>
              {indeterminate ? (
                <SvgMinus className="opal-checkbox-icon" />
              ) : (
                <SvgCheck className="opal-checkbox-icon" />
              )}
            </div>
          )}
        </div>
      </div>
    </InputTooltip>
  );
}

export { InputCheckbox, type InputCheckboxProps, type CheckboxState };
