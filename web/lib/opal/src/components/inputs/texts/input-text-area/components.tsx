"use client";

import { InputContainer } from "@opal/components/inputs/container";
import "@opal/components/inputs/texts/input-type-in/styles.css";
import "@opal/components/inputs/texts/input-text-area/styles.css";
import React from "react";
import type { InputVariants, RichStr, WithoutStyles } from "@opal/types";
import { cn, mergeRefs } from "@opal/utils";
import {
  InputTooltip,
  useInputDisabled,
} from "@opal/components/inputs/disabled";
import { InputLoader } from "@opal/components/inputs/loading";

interface InputTextAreaProps extends WithoutStyles<
  Omit<
    React.TextareaHTMLAttributes<HTMLTextAreaElement>,
    "disabled" | "readOnly"
  >
> {
  variant?: InputVariants;

  /** Shown on hover, in any state. A disabled row's reason replaces it. */
  tooltip?: string | RichStr;
  /**
   * Work behind the field is running, such as saving its value. A spinner
   * shows; the field stays fully usable and keeps its normal look.
   */
  loading?: boolean;

  /**
   * Grow with content between `rows` and `maxRows`. Disables manual
   * resizing.
   */
  autoResize?: boolean;

  /** Row cap for `autoResize`. Content beyond it scrolls. */
  maxRows?: number;

  /** Allow manual vertical resizing. Ignored when `autoResize` is set. */
  resizable?: boolean;

  /** Slot over the top-right corner of the field. The text keeps clear of it. */
  rightSection?: React.ReactNode;

  /** Monospace text, for code or queries. */
  mono?: boolean;

  ref?: React.Ref<HTMLTextAreaElement>;
}

/**
 * Multiline text field on the `.opal-input` chrome.
 *
 * Inside `InputHorizontal` or `InputVertical`, the row's `disabled` sets the
 * `"disabled"` variant and its `disabledTooltip` applies too.
 */
function InputTextArea({
  variant: variantProp = "primary",
  tooltip,
  loading = false,
  rows = 4,
  autoResize = false,
  maxRows,
  resizable = true,
  rightSection,
  mono = false,
  ref,
  ...props
}: InputTextAreaProps) {
  const variant: InputVariants = useInputDisabled(false)
    ? "disabled"
    : variantProp;
  const disabled = variant === "disabled";
  const isReadOnly = variant === "readOnly";

  const internalRef = React.useRef<HTMLTextAreaElement | null>(null);
  const rightRef = React.useRef<HTMLDivElement | null>(null);
  const hasRightSection = !!rightSection;
  const cachedLineHeight = React.useRef<number | null>(null);

  const adjustHeight = React.useCallback(() => {
    const textarea = internalRef.current;
    if (!textarea || !autoResize) return;

    if (cachedLineHeight.current === null) {
      cachedLineHeight.current =
        parseFloat(getComputedStyle(textarea).lineHeight) || 20;
    }
    const lineHeight = cachedLineHeight.current;

    // Reset to auto so scrollHeight reflects the actual content.
    textarea.style.height = "auto";
    textarea.style.overflowY = "hidden";

    const minHeight = rows * lineHeight;
    const maxHeight = maxRows ? maxRows * lineHeight : Infinity;

    const contentHeight = textarea.scrollHeight;
    const clampedHeight = Math.min(
      Math.max(contentHeight, minHeight),
      maxHeight
    );

    textarea.style.height = `${clampedHeight}px`;
    textarea.style.overflowY = contentHeight > maxHeight ? "auto" : "hidden";
  }, [autoResize, rows, maxRows]);

  // `loading` narrows the field, so wrapping can change.
  React.useEffect(() => {
    adjustHeight();
  }, [adjustHeight, props.value, loading]);

  // A new width rewraps the text. The height it sets is not a new width, so
  // this does not loop.
  React.useEffect(() => {
    const textarea = internalRef.current;
    if (!textarea || !autoResize) return;
    let width = textarea.clientWidth;
    const observer = new ResizeObserver(() => {
      if (textarea.clientWidth === width) return;
      width = textarea.clientWidth;
      adjustHeight();
    });
    observer.observe(textarea);
    return () => observer.disconnect();
  }, [adjustHeight, autoResize]);

  // The slot covers the field's top-end corner, so the field spans the full
  // width and its resize handle sits at the corner. The text keeps clear of
  // the slot.
  React.useLayoutEffect(() => {
    const slot = rightRef.current;
    const textarea = internalRef.current;
    if (!slot || !textarea) return;
    // The slot follows the page's direction, but the text's own direction
    // (dir="auto") can differ, so the space goes on the slot's physical side.
    const direction =
      getComputedStyle(slot).direction ||
      slot.closest("[dir]")?.getAttribute("dir");
    const side = direction === "rtl" ? "paddingLeft" : "paddingRight";
    const fit = () => {
      textarea.style[side] = `calc(${slot.offsetWidth}px + 0.25rem)`;
    };
    fit();
    const observer = new ResizeObserver(fit);
    observer.observe(slot);
    return () => {
      observer.disconnect();
      textarea.style[side] = "";
    };
  }, [hasRightSection]);

  return (
    <InputTooltip tooltip={tooltip}>
      <InputContainer
        aria-busy={loading || undefined}
        className="opal-input-textarea"
        variant={variant}
        grows
      >
        <textarea
          ref={mergeRefs(internalRef, ref)}
          dir="auto"
          disabled={disabled}
          readOnly={isReadOnly}
          className={cn(
            "opal-input-field opal-input-textarea-field",
            autoResize || !resizable ? "resize-none" : "resize-y"
          )}
          data-mono={mono || undefined}
          rows={rows}
          {...props}
          // After the spread so uncontrolled typing also resizes. The effect
          // covers programmatic value changes.
          onInput={(event) => {
            adjustHeight();
            props.onInput?.(event);
          }}
        />
        {/* Before the field's own controls; the field stays usable. The
            right section sits over the field's corner, so the loader goes
            in it there, and the field's padding makes room for both. */}
        {rightSection ? (
          <div ref={rightRef} className="opal-input-textarea-right">
            {loading && <InputLoader />}
            {rightSection}
          </div>
        ) : (
          loading && <InputLoader />
        )}
      </InputContainer>
    </InputTooltip>
  );
}

export { InputTextArea, type InputTextAreaProps };
