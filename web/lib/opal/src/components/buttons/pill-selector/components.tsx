"use client";

import { Button, Card } from "@opal/components";
import { toPlainString } from "@opal/components/text/InlineMarkdown";
import { Content, Section } from "@opal/layouts";
import type { IconFunctionComponent, RichStr } from "@opal/types";
import { cn } from "@opal/utils";

export interface PillSelectorOption<T extends string> {
  value: T;
  label: string | RichStr;
  icon: IconFunctionComponent;
  description?: string | RichStr;
  disabled?: boolean;
}

export type PillSelectorProps<T extends string> = {
  "aria-label": string;
  options: readonly PillSelectorOption<T>[];
  value: NoInfer<T> | null;
} & (
  | {
      readOnly?: false;
      onChange: (value: T) => void;
      disabled?: boolean;
      showLabels?: boolean;
    }
  | { readOnly: true }
);

export function PillSelector<T extends string>(props: PillSelectorProps<T>) {
  const { options, value } = props;
  return (
    <div className="shrink-0">
      <Card padding={0.5} rounding={3} color="background-tint-02">
        <Section
          flexDirection="row"
          width="auto"
          height="auto"
          gap={0.25}
          role="group"
          aria-label={props["aria-label"]}
        >
          {options.map((option) => {
            const selected = option.value === value;
            if (props.readOnly && !selected) return null;

            return (
              <span
                key={option.value}
                className={cn(
                  "rounded-08 border",
                  selected
                    ? "bg-background-neutral-00 border-border-01 shadow-box-00"
                    : "border-transparent"
                )}
              >
                {props.readOnly ? (
                  <Section width="auto" height="auto" padding={[1, 1.5]}>
                    <Content
                      icon={option.icon}
                      title={option.label}
                      titleTooltip={option.description}
                      font="secondary-action"
                      width="fit"
                    />
                  </Section>
                ) : (
                  <Button
                    icon={option.icon}
                    disabled={props.disabled || option.disabled}
                    aria-pressed={selected}
                    aria-label={
                      props.showLabels ? undefined : toPlainString(option.label)
                    }
                    tooltip={option.description ?? option.label}
                    size="sm"
                    prominence="internal"
                    interaction={selected ? "active" : undefined}
                    onClick={() => props.onChange(option.value)}
                  >
                    {props.showLabels ? option.label : undefined}
                  </Button>
                )}
              </span>
            );
          })}
        </Section>
      </Card>
    </div>
  );
}
