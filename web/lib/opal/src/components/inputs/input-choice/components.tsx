"use client";

import {
  Button,
  type ButtonProps,
} from "@opal/components/buttons/button/components";
import { useInputDisabled } from "@opal/components/inputs/disabled";
import { toPlainString } from "@opal/components/text/InlineMarkdown";
import { Content, Section } from "@opal/layouts";
import type { IconFunctionComponent, RichStr } from "@opal/types";
import { mergeRefs } from "@opal/utils";
import { useRef } from "react";
import { useTabIndicator } from "@opal/components/tabs/hooks";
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

const OPTION_SELECTOR = ".opal-input-choice-option";

/**
 * The strip, and the surface of the selected option. The surface slides from
 * option to option, as the surface of `Tabs` does.
 */
export function InputChoiceStrip({
  ref,
  children,
  ...props
}: InputChoiceStripProps) {
  const stripRef = useRef<HTMLDivElement>(null);
  const { style, animate } = useTabIndicator(
    stripRef,
    stripRef,
    undefined,
    OPTION_SELECTOR
  );
  return (
    <div
      ref={mergeRefs(stripRef, ref)}
      className="opal-input-choice"
      role="group"
      {...props}
    >
      <div
        className="opal-input-choice-surface"
        data-animate={animate || undefined}
        style={{
          transform: `translate(${style.left}px, ${style.top}px)`,
          width: style.width,
          height: style.height,
          opacity: style.opacity,
        }}
      />
      {children}
    </div>
  );
}

function optionAttributes(selected: boolean, size: ButtonProps["size"]) {
  return {
    className: "opal-input-choice-option",
    "data-state": selected ? "active" : "inactive",
    "data-size": size === "sm" ? "sm" : undefined,
  };
}

export function InputChoiceButton({
  selected,
  ...props
}: ButtonProps & { selected: boolean }) {
  return (
    <span {...optionAttributes(selected, props.size)}>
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
            <span key={option.value} {...optionAttributes(true, "md")}>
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
