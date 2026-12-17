"use client";

import { useTranslations } from "next-intl";
import { PillSelector } from "@opal/components";
import { SvgCode, SvgEye } from "@opal/icons";

export type InstructionsDisplayMode = "rendered" | "raw";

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
    <PillSelector
      aria-label={t("instructionsToggle.group.ariaLabel")}
      value={value}
      onChange={onChange}
      options={[
        {
          value: "rendered",
          label: t("instructionsToggle.rendered.label"),
          icon: SvgEye,
        },
        {
          value: "raw",
          label: t("instructionsToggle.raw.label"),
          icon: SvgCode,
        },
      ]}
    />
  );
}
