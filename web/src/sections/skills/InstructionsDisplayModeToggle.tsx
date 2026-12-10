"use client";

import { useTranslations } from "next-intl";
import { Card, SelectButton } from "@opal/components";
import { Section } from "@opal/layouts";
import { SvgCode, SvgEye } from "@opal/icons";
import type { IconFunctionComponent } from "@opal/types";

export type InstructionsDisplayMode = "rendered" | "raw";

// Modules cannot call hooks, so the options hold message keys (inside the
// `skills.sections` namespace) and the component resolves them with `t`.
type DisplayModeOption = {
  value: InstructionsDisplayMode;
  labelKey: string;
  icon: IconFunctionComponent;
};

const OPTIONS = [
  {
    value: "rendered",
    labelKey: "instructionsToggle.rendered.label",
    icon: SvgEye,
  },
  { value: "raw", labelKey: "instructionsToggle.raw.label", icon: SvgCode },
] as const satisfies readonly DisplayModeOption[];

interface InstructionsDisplayModeToggleProps {
  value: InstructionsDisplayMode;
  onChange: (value: InstructionsDisplayMode) => void;
}

/** Rendered or raw markdown, as the selected one of two icon buttons. */
export default function InstructionsDisplayModeToggle({
  value,
  onChange,
}: InstructionsDisplayModeToggleProps) {
  const t = useTranslations("skills.sections");

  return (
    <Section
      width="fit"
      height="auto"
      role="group"
      aria-label={t("instructionsToggle.group.ariaLabel")}
    >
      <Card padding={0.5} rounding={3} border="solid">
        <Section flexDirection="row" width="auto" height="auto" gap={0.25}>
          {OPTIONS.map((option) => {
            const isSelected = option.value === value;
            const label = t(option.labelKey);
            return (
              <SelectButton
                key={option.value}
                size="sm"
                icon={option.icon}
                state={isSelected ? "selected" : "empty"}
                aria-label={label}
                aria-pressed={isSelected}
                tooltip={label}
                onClick={() => onChange(option.value)}
              />
            );
          })}
        </Section>
      </Card>
    </Section>
  );
}
