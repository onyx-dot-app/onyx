"use client";

import type { ReactNode } from "react";
import { useTranslations } from "next-intl";
import { InputTextArea, InputTypeIn, Presence } from "@opal/components";
import { InputVertical, Section } from "@opal/layouts";
import type { IconFunctionComponent } from "@opal/types";
import IntegrationSection from "@/sections/integrations/IntegrationSection";

interface IntegrationIdentitySectionProps {
  name: string;
  onNameChange: (value: string) => void;
  description: string;
  onDescriptionChange: (value: string) => void;
  /** Show the error of an empty name. */
  showErrors: boolean;
  disabled: boolean;
  /** The logo at the start of the name field. */
  icon?: IconFunctionComponent;
  /** The rows above the name, such as where Onyx reaches the integration. */
  children?: ReactNode;
  /** Set on a create form that first asks only for the rows above: the name
   * and description animate in when it turns true, and stay. */
  revealed?: boolean;
  /** Controls at the end of the card, under the description, such as the
   * Continue of a create form. */
  footer?: ReactNode;
  /** Enter in the name field, such as Continue on a create form. */
  onNameEnter?: () => void;
}

/** The main card of an integration: where Onyx reaches it, then its name
 * and description, which every member sees. An empty name is an error; the
 * description is optional. */
export default function IntegrationIdentitySection({
  name,
  onNameChange,
  description,
  onDescriptionChange,
  showErrors,
  disabled,
  icon,
  children,
  revealed,
  footer,
  onNameEnter,
}: IntegrationIdentitySectionProps) {
  const t = useTranslations("admin.integrations.add");
  const fields = (
    <Section gap={4} alignItems="stretch" height="auto">
      <InputVertical
        title={t("name.title")}
        error={showErrors && !name.trim() ? t("name.required") : undefined}
      >
        <InputTypeIn
          aria-label={t("name.title")}
          placeholder={t("name.placeholder")}
          icon={icon}
          value={name}
          variant={disabled ? "disabled" : "primary"}
          onChange={(event) => onNameChange(event.target.value)}
          onKeyDown={(event) => {
            // An IME's Enter picks a candidate, not Continue.
            if (
              event.key !== "Enter" ||
              event.nativeEvent.isComposing ||
              !onNameEnter
            )
              return;
            event.preventDefault();
            onNameEnter();
          }}
        />
      </InputVertical>
      <InputVertical title={t("description.title")} suffix="optional">
        <InputTextArea
          aria-label={t("description.title")}
          placeholder={t("description.placeholder")}
          rows={3}
          value={description}
          variant={disabled ? "disabled" : "primary"}
          onChange={(event) => onDescriptionChange(event.target.value)}
        />
      </InputVertical>
      {footer && (
        <Section flexDirection="row" justifyContent="end" height="auto">
          {footer}
        </Section>
      )}
    </Section>
  );
  return (
    <IntegrationSection title={t("details.title")}>
      {children}
      {revealed === undefined ? (
        fields
      ) : (
        <Presence show={revealed} from="below" grow>
          {fields}
        </Presence>
      )}
    </IntegrationSection>
  );
}
