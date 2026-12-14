"use client";

import { useTranslations } from "next-intl";
import { InputTypeIn } from "@opal/components";
import { InputVertical, Section } from "@opal/layouts";
import type { IconFunctionComponent } from "@opal/types";

interface IntegrationNameFieldProps {
  value: string;
  onChange: (value: string) => void;
  /** Show the error of an empty name. */
  showErrors: boolean;
  disabled?: boolean;
  /** The logo beside the field, on the review step of an add. */
  icon?: IconFunctionComponent;
}

/** The name of an integration, which every member sees. An empty name is an
 * error. */
export default function IntegrationNameField({
  value,
  onChange,
  showErrors,
  disabled = false,
  icon: Icon,
}: IntegrationNameFieldProps) {
  const t = useTranslations("admin.integrations.add.name");
  const field = (
    <InputVertical
      title={t("title")}
      error={showErrors && !value.trim() ? t("required") : undefined}
    >
      <InputTypeIn
        aria-label={t("title")}
        placeholder={t("placeholder")}
        value={value}
        variant={disabled ? "disabled" : "primary"}
        onChange={(event) => onChange(event.target.value)}
      />
    </InputVertical>
  );
  if (!Icon) return field;
  return (
    <Section flexDirection="row" alignItems="end" gap={1} height="auto">
      <Section width="auto" height="auto" padding={[0, 0, 2, 0]}>
        <Icon size={24} />
      </Section>
      {field}
    </Section>
  );
}
