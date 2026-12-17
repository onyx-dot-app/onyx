"use client";

import { useTranslations } from "next-intl";
import { Button, Card } from "@opal/components";
import { Content, Section } from "@opal/layouts";
import { SvgCheckCircle, SvgHelpCircle, SvgSlash } from "@opal/icons";
import type { IconFunctionComponent } from "@opal/types";
import type { EffectivePolicy, PolicyValue } from "@/lib/integrations/types";
import { cn } from "@opal/utils";

type PolicyToggleProps = {
  /** `null` presses no button, for a value that is not set. A run's Auto
   *  presses none: it is never a value that a person picks. */
  value: EffectivePolicy | null;
  disabled?: boolean;
  /** Values that stay unavailable while the other values can change. */
  disabledValues?: readonly EffectivePolicy[];
  label?: string;
  /** Each choice shows its name beside its icon, not only in a tooltip. */
  showLabels?: boolean;
} & (
  | { readOnly?: false; onChange: (value: PolicyValue) => void }
  /** Only the chosen value, with its name, on the same surface. */
  | { readOnly: true; onChange?: never }
);

export interface PolicyOption {
  value: PolicyValue;
  label: string;
  /** What the choice does, in words for a user who does not know the term. */
  description: string;
  icon: IconFunctionComponent;
}

export function usePolicyOptions(): PolicyOption[] {
  const t = useTranslations("actions.policyToggle");
  return [
    {
      value: "allow",
      label: t("always.label"),
      description: t("always.description"),
      icon: SvgCheckCircle,
    },
    {
      value: "ask",
      label: t("ask.label"),
      description: t("ask.description"),
      icon: SvgHelpCircle,
    },
    {
      value: "blocked",
      label: t("deny.label"),
      description: t("deny.description"),
      icon: SvgSlash,
    },
  ];
}

export default function PolicyToggle({
  value,
  onChange,
  disabled = false,
  disabledValues = [],
  label,
  showLabels = false,
  readOnly = false,
}: PolicyToggleProps) {
  const policyOptions = usePolicyOptions();

  return (
    <div className="shrink-0">
      <Card padding={0.5} rounding={3} color="background-tint-02">
        <Section
          flexDirection="row"
          width="auto"
          height="auto"
          gap={0.25}
          role="group"
          aria-label={label}
        >
          {policyOptions.map((option) =>
            readOnly ? (
              option.value === value && (
                <span
                  key={option.value}
                  className="rounded-08 border bg-background-neutral-00 border-border-01 shadow-box-00"
                >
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
              )
            ) : (
              // The chosen option sits on a raised surface, like the selected
              // tab of contained Tabs; the others keep a clear border so the
              // row does not shift. Opal has no pressed-button group with this
              // surface, so it is drawn here.
              <span
                key={option.value}
                className={cn(
                  "rounded-08 border",
                  value === option.value
                    ? "bg-background-neutral-00 border-border-01 shadow-box-00"
                    : "border-transparent"
                )}
              >
                <Button
                  icon={option.icon}
                  disabled={disabled || disabledValues.includes(option.value)}
                  aria-pressed={value === option.value}
                  aria-label={showLabels ? undefined : option.label}
                  tooltip={option.description}
                  size="sm"
                  // No hover fill, so the chosen option's surface stays
                  // white; hover only darkens the icon.
                  prominence="internal"
                  interaction={value === option.value ? "active" : undefined}
                  onClick={() => onChange?.(option.value)}
                >
                  {showLabels ? option.label : undefined}
                </Button>
              </span>
            )
          )}
        </Section>
      </Card>
    </div>
  );
}
