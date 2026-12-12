"use client";

import { useTranslations } from "next-intl";
import { InputTypeIn } from "@opal/components";
import { InputVertical } from "@opal/layouts";

interface IntegrationNameFieldProps {
  value: string;
  onChange: (value: string) => void;
  /** Show the error of an empty name. */
  showErrors: boolean;
  disabled?: boolean;
}

/** The name of an integration, which every member sees. An empty name is an
 * error. */
export default function IntegrationNameField({
  value,
  onChange,
  showErrors,
  disabled = false,
}: IntegrationNameFieldProps) {
  const t = useTranslations("admin.integrations.add.name");
  return (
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
}
