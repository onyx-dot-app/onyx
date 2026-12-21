"use client";

import { useLayoutEffect, useRef } from "react";
import { HexColorPicker } from "react-colorful";
import { Button } from "@opal/components/buttons/button/components";
import "@opal/components/inputs/input-color/styles.css";
import { Popover } from "@opal/components";
import { Text } from "@opal/components/text/components";
import InputTypeIn, {
  type InputTypeInProps,
} from "@opal/components/inputs/texts/input-type-in/components";
import { useInputDisabled } from "@opal/components/inputs/disabled";
import { useOpalStrings } from "@opal/strings";
import type { IconProps } from "@opal/types";
import { mergeRefs } from "@opal/utils";

const HEX_DIGITS = 6;
const HEX_COLOR = /^#[0-9a-f]{6}$/i;
const NOT_HEX_DIGIT = /[^0-9a-f]/gi;

/** At most six hex digits, with no `#`. */
function hexDigitsOf(text: string): string {
  return text.replace(NOT_HEX_DIGIT, "").slice(0, HEX_DIGITS);
}

function SvgColorSwatch({ size, ...props }: IconProps) {
  return (
    <svg viewBox="0 0 16 16" width={size} height={size} {...props}>
      <rect
        x="1"
        y="1"
        width="14"
        height="14"
        rx="3"
        fill="var(--opal-input-color-swatch)"
        stroke="var(--border-02)"
      />
    </svg>
  );
}

interface InputColorProps extends Omit<
  InputTypeInProps,
  | "value"
  | "onChange"
  | "placeholder"
  | "leftChildren"
  | "monospace"
  | "maxLength"
> {
  /** Empty, or `#` and up to six hex digits. A color is complete at six. */
  value: string;
  onChange: (value: string) => void;
  /** A hex color. Also the swatch color while the value is not a complete color. */
  placeholder: string;
  /** The picker button's tooltip and name. Default: "Pick a color". */
  pickerLabel?: string;
  disabled?: boolean;
}

/**
 * A hex color field (`#rrggbb`) with a swatch that opens a color picker.
 *
 * Inside `InputHorizontal` or `InputVertical`, the row's `disabled` and
 * `disabledTooltip` apply to it too.
 */
function InputColor({
  value,
  onChange,
  placeholder,
  pickerLabel: pickerLabelProp,
  disabled: disabledProp,
  variant,
  ref,
  ...props
}: InputColorProps) {
  const inputRef = useRef<HTMLInputElement>(null);
  // Where the caret goes after the next render: after the digits that were
  // before it, so a dropped character does not move it to the end.
  const caretRef = useRef<number | null>(null);
  useLayoutEffect(() => {
    const caret = caretRef.current;
    caretRef.current = null;
    if (caret !== null) inputRef.current?.setSelectionRange(caret, caret);
  });

  // The field holds the digits only. The `#` is a fixed mark before it, so
  // the user cannot type, select or delete it.
  function handleChange(event: React.ChangeEvent<HTMLInputElement>) {
    const { value: text, selectionStart } = event.target;
    const digits = hexDigitsOf(text);
    caretRef.current = hexDigitsOf(
      text.slice(0, selectionStart ?? text.length)
    ).length;
    onChange(digits ? `#${digits}` : "");
  }

  const disabled = useInputDisabled(disabledProp);
  const strings = useOpalStrings();
  const pickerLabel = pickerLabelProp ?? strings.colorPick;
  const shownColor = HEX_COLOR.test(value) ? value : placeholder;
  const swatchStyle: React.CSSProperties &
    Record<"--opal-input-color-swatch", string> = {
    "--opal-input-color-swatch": shownColor,
  };

  return (
    <InputTypeIn
      {...props}
      ref={mergeRefs(inputRef, ref)}
      monospace
      clearButton
      placeholder={hexDigitsOf(placeholder)}
      variant={disabled ? "disabled" : variant}
      leftChildren={
        <div className="opal-input-color-left" style={swatchStyle}>
          <Popover>
            <Popover.Trigger asChild>
              <Button
                icon={SvgColorSwatch}
                prominence="internal"
                size="sm"
                disabled={disabled}
                tooltip={pickerLabel}
                aria-label={pickerLabel}
              />
            </Popover.Trigger>
            <Popover.Content
              align="start"
              padding={2}
              // A click here bubbles through the portal to the field, which
              // would take focus and close the picker mid-drag.
              onClick={(event) => event.preventDefault()}
            >
              <HexColorPicker color={shownColor} onChange={onChange} />
            </Popover.Content>
          </Popover>
          <div className="opal-input-color-hash" aria-hidden>
            <Text
              font="secondary-mono"
              color={value && !disabled ? "text-04" : "text-02"}
            >
              #
            </Text>
          </div>
        </div>
      }
      value={hexDigitsOf(value)}
      onChange={handleChange}
    />
  );
}

export { InputColor, type InputColorProps };
