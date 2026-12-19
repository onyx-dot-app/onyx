"use client";

import {
  Button,
  type ButtonProps,
} from "@opal/components/buttons/button/components";
import { useInputDisabled } from "@opal/components/inputs/disabled";
import { toPlainString } from "@opal/components/text/InlineMarkdown";
import { Content, Section } from "@opal/layouts";
import type { IconFunctionComponent, RichStr } from "@opal/types";
import { cn } from "@opal/utils";
import "@opal/components/inputs/input-choice/styles.css";

export interface InputChoiceOption<T extends string> {
  value: T;
  label: string | RichStr;
  icon?: IconFunctionComponent;
  description?: string | RichStr;
  disabled?: boolean;
}

export type InputChoiceProps<T extends string> = {
  options: readonly InputChoiceOption<T>[];
  /** A null value leaves all buttons unpressed. */
  value: NoInfer<T> | null;
  label?: string;
  "data-testid"?: string;
} & (
  | {
      readOnly?: false;
      onValueChange: (value: T) => void;
      size?: "md" | "sm";
      disabled?: boolean;
      iconOnly?: boolean;
      readingAid?: boolean;
    }
  | { readOnly: true }
);

type InputChoiceStripProps = Omit<
  React.ComponentPropsWithRef<"div">,
  "className" | "role" | "style"
>;

export function InputChoiceStrip(props: InputChoiceStripProps) {
  return (
    <div
      className="opal-input-choice inline-flex max-w-full shrink-0 items-center overflow-x-auto bg-background-tint-02"
      role="group"
      {...props}
    />
  );
}

function choiceSurface(selected: boolean) {
  return cn(
    "opal-input-choice-option shrink-0 border",
    selected
      ? "bg-background-neutral-00 border-border-01 shadow-box-00"
      : "border-transparent"
  );
}

export function InputChoiceButton({
  selected,
  ...props
}: ButtonProps & { selected: boolean }) {
  return (
    <span className={choiceSurface(selected)}>
      <Button
        prominence="internal"
        interaction={selected ? "active" : undefined}
        aria-pressed={selected}
        {...props}
      />
    </span>
  );
}

export function InputChoice<T extends string>(props: InputChoiceProps<T>) {
  const { options, value, label } = props;
  const disabled = useInputDisabled(
    !props.readOnly && props.disabled,
    !props.readOnly && props.readingAid
  );

  return (
    <InputChoiceStrip aria-label={label} data-testid={props["data-testid"]}>
      {options.map((option) => {
        const selected = option.value === value;
        if (props.readOnly) {
          return selected ? (
            <span key={option.value} className={choiceSurface(true)}>
              <Section width="auto" height="auto" padding={[1, 1.5]}>
                <Content
                  icon={option.icon}
                  title={option.label}
                  titleTooltip={option.description}
                  font="secondary-action"
                  width="fit"
                />
              </Section>
            </span>
          ) : null;
        }
        const shared = {
          size: props.size ?? "md",
          selected,
          disabled: disabled || option.disabled,
          onClick: () => props.onValueChange(option.value),
        };
        return props.iconOnly && option.icon ? (
          <InputChoiceButton
            key={option.value}
            {...shared}
            icon={option.icon}
            aria-label={toPlainString(option.label)}
            tooltip={option.description ?? option.label}
          />
        ) : (
          <InputChoiceButton
            key={option.value}
            {...shared}
            icon={option.icon}
            tooltip={option.description}
          >
            {option.label}
          </InputChoiceButton>
        );
      })}
    </InputChoiceStrip>
  );
}
