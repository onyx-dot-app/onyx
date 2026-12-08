"use client";

import { useTranslations } from "next-intl";
import { Button, Card } from "@opal/components";
import { Section } from "@opal/layouts";
import {
  SvgCheckCircle,
  SvgHelpCircle,
  SvgSlash,
  SvgSparkle,
} from "@opal/icons";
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
    { value: "auto", label: t("auto.label"), icon: SvgSparkle },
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
          {policyOptions.map((option) => (
            <Button
              key={option.value}
              icon={option.icon}
              disabled={disabled || disabledValues.includes(option.value)}
              aria-pressed={value === option.value}
              aria-label={option.label}
              tooltip={option.label}
              size="sm"
              prominence="tertiary"
              interaction={value === option.value ? "hover" : undefined}
              onClick={() => onChange(option.value)}
            />
          ))}
        </Section>
      </Card>
    </div>
  );
}
