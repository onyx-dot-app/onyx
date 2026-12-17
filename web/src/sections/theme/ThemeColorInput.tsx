"use client";

import {
  Button,
  InputTypeIn,
  Popover,
  type InputTypeInProps,
} from "@opal/components";
import type { IconProps } from "@opal/types";
import { HexColorPicker } from "react-colorful";
import { isHexColor } from "@/lib/settings/themeColors";

function SvgColorSwatch({ size, ...props }: IconProps) {
  return (
    <svg viewBox="0 0 16 16" width={size} height={size} {...props}>
      <rect
        x="1"
        y="1"
        width="14"
        height="14"
        rx="3"
        fill="var(--swatch-color)"
        stroke="var(--border-02)"
      />
    </svg>
  );
}

interface ThemeColorInputProps extends Omit<
  InputTypeInProps,
  "value" | "onChange" | "placeholder" | "leftChildren"
> {
  value: string;
  /** Also the swatch color while the field is empty or not a hex color. */
  placeholder: string;
  pickerLabel: string;
  disabled?: boolean;
  onValueChange: (value: string) => void;
}

export default function ThemeColorInput({
  value,
  placeholder,
  pickerLabel,
  disabled,
  variant,
  onValueChange,
  ...props
}: ThemeColorInputProps) {
  const shownColor = isHexColor(value) ? value : placeholder;
  const swatchStyle: React.CSSProperties & Record<"--swatch-color", string> = {
    "--swatch-color": shownColor,
  };

  return (
    <InputTypeIn
      {...props}
      monospace
      clearButton
      placeholder={placeholder}
      variant={disabled ? "disabled" : variant}
      leftChildren={
        <div style={swatchStyle}>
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
              <HexColorPicker color={shownColor} onChange={onValueChange} />
            </Popover.Content>
          </Popover>
        </div>
      }
      value={value}
      onChange={(event) => onValueChange(event.target.value.trim())}
    />
  );
}
