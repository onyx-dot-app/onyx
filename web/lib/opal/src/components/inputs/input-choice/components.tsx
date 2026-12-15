"use client";

import { SelectButton } from "@opal/components/buttons/select-button/components";
import { useInputDisabled } from "@opal/components/inputs/disabled";
import type { IconFunctionComponent } from "@opal/types";

export interface InputChoiceOption<T extends string> {
  value: T;
  /** The option's text. With `iconOnly`, its tooltip and accessible name. */
  label: string;
  icon?: IconFunctionComponent;
  /** This option stays unavailable while the others can change. */
  disabled?: boolean;
}

export interface InputChoiceProps<T extends string> {
  options: readonly InputChoiceOption<T>[];
  /** `null` selects no option, for a value that is not set. */
  value: T | null;
  onValueChange: (value: T) => void;
  /** The accessible name of the group. */
  label?: string;
  size?: "md" | "sm";
  /** Disables every option. */
  disabled?: boolean;
  /** Shows each option that has an icon as the icon alone. */
  iconOnly?: boolean;
}

type InputChoiceStripProps = Omit<
  React.HTMLAttributes<HTMLDivElement>,
  "className" | "role" | "style"
>;

/** The bordered strip that holds the options of one choice. */
export function InputChoiceStrip(props: InputChoiceStripProps) {
  return (
    <div
      className="inline-flex max-w-full shrink-0 items-center overflow-x-auto rounded-12 border border-border-02 bg-background-tint-03 p-0.5"
      role="group"
      {...props}
    />
  );
}

/**
 * Picks one of a few options that show side by side in a strip. Use it for
 * two to five short options; `InputSingleSelect` holds a longer set.
 */
export function InputChoice<T extends string>({
  options,
  value,
  onValueChange,
  label,
  size = "md",
  disabled: disabledProp,
  iconOnly = false,
}: InputChoiceProps<T>) {
  const disabled = useInputDisabled(disabledProp);

  return (
    <InputChoiceStrip aria-label={label}>
      {options.map((option) => {
        const selected = option.value === value;
        const shared = {
          size,
          state: selected ? "selected" : "empty",
          "aria-pressed": selected,
          disabled: disabled || option.disabled,
          onClick: () => onValueChange(option.value),
        } as const;
        return iconOnly && option.icon ? (
          <SelectButton
            key={option.value}
            {...shared}
            icon={option.icon}
            aria-label={option.label}
            tooltip={option.label}
          />
        ) : (
          <SelectButton key={option.value} {...shared} icon={option.icon}>
            {option.label}
          </SelectButton>
        );
      })}
    </InputChoiceStrip>
  );
}
