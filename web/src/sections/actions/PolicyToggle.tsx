"use client";

import { useTranslations } from "next-intl";
import { Card, SelectButton } from "@opal/components";
import { Section } from "@opal/layouts";
import { SvgCheckCircle, SvgHelpCircle, SvgSlash } from "@opal/icons";
import type { IconFunctionComponent } from "@opal/types";
import type { PolicyValue } from "@/lib/integrations/types";

interface PolicyToggleProps {
  /** `null` presses no button, for a value that is not set. */
  value: PolicyValue | null;
  disabled?: boolean;
  /** Values that stay unavailable while the other values can change. */
  disabledValues?: readonly PolicyValue[];
  label?: string;
  onChange: (value: PolicyValue) => void;
}

export interface PolicyOption {
  value: PolicyValue;
  label: string;
  icon: IconFunctionComponent;
}

export function usePolicyOptions(): PolicyOption[] {
  const t = useTranslations("actions.policyToggle");
  return [
    { value: "allow", label: t("always.label"), icon: SvgCheckCircle },
    { value: "ask", label: t("ask.label"), icon: SvgHelpCircle },
    { value: "blocked", label: t("deny.label"), icon: SvgSlash },
  ];
}

export default function PolicyToggle({
  value,
  onChange,
  disabled = false,
  disabledValues = [],
  label,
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
          {/* The chosen policy shows in the selection color, not as a hover
              look, so it reads at a glance. */}
          {policyOptions.map((option) => (
            <SelectButton
              key={option.value}
              icon={option.icon}
              variant="select-heavy"
              state={value === option.value ? "selected" : "empty"}
              disabled={disabled || disabledValues.includes(option.value)}
              aria-pressed={value === option.value}
              aria-label={option.label}
              tooltip={option.label}
              size="sm"
              onClick={() => onChange(option.value)}
            />
          ))}
        </Section>
      </Card>
    </div>
  );
}
