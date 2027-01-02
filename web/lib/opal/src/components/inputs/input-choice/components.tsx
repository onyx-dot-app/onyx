"use client";

import { Button } from "@opal/components/buttons/button/components";
import { useInputDisabled } from "@opal/components/inputs/disabled";
import { InputLoader } from "@opal/components/inputs/loading";
import { toPlainString } from "@opal/components/text/InlineMarkdown";
import { Content, Section } from "@opal/layouts";
import type { IconFunctionComponent, RichStr } from "@opal/types";
import { useRef } from "react";
import { useTabIndicator } from "@opal/components/tabs/hooks";
import "@opal/components/inputs/input-choice/styles.css";

export interface InputChoiceOption<T extends string> {
  value: T;
  label: string | RichStr;
  icon?: IconFunctionComponent;
  /** An icon after the label. */
  rightIcon?: IconFunctionComponent;
  description?: string | RichStr;
  disabled?: boolean;
  /** The accessible name, when the label alone does not say enough. */
  ariaLabel?: string;
  /** For an option that opens a dialog: the dialog it has, and its state. */
  "aria-haspopup"?: "dialog";
  "aria-expanded"?: boolean;
  "data-testid"?: string;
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
      /**
       * Work behind the choice is running. A spinner shows at the end of the
       * strip, and the options stay usable. @default false
       */
      loading?: boolean;
    }
  | { readOnly: true }
);

const OPTION_SELECTOR = ".opal-input-choice-option";

function optionAttributes(selected: boolean, size: "md" | "sm") {
  return {
    className: "opal-input-choice-option",
    "data-state": selected ? "active" : "inactive",
    "data-size": size === "sm" ? "sm" : undefined,
  };
}

/** The step that a key asks for, or null for a key that does not move. */
function keyStep(
  key: string,
  rtl: boolean
): "next" | "previous" | "first" | "last" | null {
  switch (key) {
    case "ArrowRight":
      return rtl ? "previous" : "next";
    case "ArrowLeft":
      return rtl ? "next" : "previous";
    case "ArrowDown":
      return "next";
    case "ArrowUp":
      return "previous";
    case "Home":
      return "first";
    case "End":
      return "last";
    default:
      return null;
  }
}

/**
 * Picks one of a few options in a tinted strip. One surface slides from the
 * selected option to the next, as the surface of `Tabs` does, and the keys
 * are those of `Tabs`: the strip is one tab stop, and the arrow keys, Home
 * and End move to an option and select it.
 */
export function InputChoice<T extends string>(props: InputChoiceProps<T>) {
  const { options, value, label } = props;
  const disabled = useInputDisabled(
    !props.readOnly && props.disabled,
    !props.readOnly && props.readingAid
  );
  const stripRef = useRef<HTMLDivElement>(null);
  const { style, animate } = useTabIndicator(
    stripRef,
    stripRef,
    value ?? undefined,
    OPTION_SELECTOR
  );
  const size = props.readOnly ? "md" : (props.size ?? "md");
  const usable = options.filter((option) => !disabled && !option.disabled);
  // The one option that Tab reaches: the selected one, or the first.
  const tabStop =
    usable.find((option) => option.value === value)?.value ?? usable[0]?.value;

  function onKeyDown(event: React.KeyboardEvent<HTMLElement>, from: T) {
    if (props.readOnly) return;
    // A key with a modifier is the browser's, such as Alt+ArrowLeft for Back.
    if (event.altKey || event.ctrlKey || event.metaKey || event.shiftKey)
      return;
    const rtl = getComputedStyle(event.currentTarget).direction === "rtl";
    const step = keyStep(event.key, rtl);
    const index = usable.findIndex((option) => option.value === from);
    if (step === null || index === -1) return;
    const target =
      step === "first"
        ? usable[0]
        : step === "last"
          ? usable[usable.length - 1]
          : usable[
              (index + (step === "next" ? 1 : -1) + usable.length) %
                usable.length
            ];
    if (!target) return;
    event.preventDefault();
    stripRef.current
      ?.querySelector<HTMLElement>(
        `[data-choice-value="${CSS.escape(target.value)}"] .interactive`
      )
      ?.focus();
    // Tab can reach an option that is not selected, when the value is null.
    if (target.value !== value) props.onValueChange(target.value);
  }

  return (
    <div
      ref={stripRef}
      className="opal-input-choice"
      role="group"
      aria-label={label}
      aria-busy={(!props.readOnly && props.loading) || undefined}
      data-testid={props["data-testid"]}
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
      {options.map((option) => {
        const selected = option.value === value;
        if (props.readOnly) {
          return selected ? (
            <span key={option.value} {...optionAttributes(true, size)}>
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
          prominence: "internal",
          size,
          interaction: selected ? "active" : undefined,
          "aria-pressed": selected,
          tabIndex: option.value === tabStop ? 0 : -1,
          disabled: disabled || option.disabled,
          onClick: () => props.onValueChange(option.value),
          onKeyDown: (event: React.KeyboardEvent<HTMLElement>) =>
            onKeyDown(event, option.value),
          "aria-haspopup": option["aria-haspopup"],
          "aria-expanded": option["aria-expanded"],
          "data-testid": option["data-testid"],
        } as const;
        return (
          <span
            key={option.value}
            data-choice-value={option.value}
            {...optionAttributes(selected, size)}
          >
            {props.iconOnly && option.icon ? (
              <Button
                {...shared}
                icon={option.icon}
                aria-label={option.ariaLabel ?? toPlainString(option.label)}
                tooltip={option.description ?? option.label}
              />
            ) : (
              <Button
                {...shared}
                icon={option.icon}
                rightIcon={option.rightIcon}
                aria-label={option.ariaLabel}
                tooltip={option.description}
              >
                {option.label}
              </Button>
            )}
          </span>
        );
      })}
      {!props.readOnly && props.loading && <InputLoader />}
    </div>
  );
}
