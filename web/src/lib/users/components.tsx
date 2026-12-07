"use client";

import { useState } from "react";
import { useTranslations } from "next-intl";
import { InputSingleSelect, InputTypeIn } from "@opal/components";
import { InputHorizontal, toast } from "@opal/layouts";
import { useUser } from "@/providers/UserProvider";
import { useSettings } from "@/lib/settings/hooks";
import { WORK_ROLE_OPTIONS, WORK_ROLE_VALUES } from "@/lib/users/workRoles";
import useUserPersonalization from "@/hooks/useUserPersonalization";

// Select value for "Other". It is never stored: the free-text role is.
const OTHER_WORK_ROLE = "__other__";

interface BlurSaveTextFieldProps {
  value: string;
  /** The stored value. Blur saves only when `value` differs from it. */
  savedValue: string;
  placeholder: string;
  onChange: (value: string) => void;
  onSave: () => void;
}

/** A text field that saves on blur, and blurs on Enter. */
function BlurSaveTextField({
  value,
  savedValue,
  placeholder,
  onChange,
  onSave,
}: BlurSaveTextFieldProps) {
  return (
    <InputTypeIn
      placeholder={placeholder}
      value={value}
      onChange={(e) => onChange(e.target.value)}
      onKeyDown={(e) => {
        if (e.key === "Enter") {
          e.currentTarget.blur();
        }
      }}
      onBlur={() => {
        if (value !== savedValue) onSave();
      }}
    />
  );
}

export interface ProfileFieldsProps {
  /** Called on each keystroke in Full Name, before it saves on blur. */
  onFullNameChange?: (value: string) => void;
}

/**
 * The user's Full Name, Nickname and Role, each saved on blur. Account
 * settings and onboarding both show these rows, so the two read the same.
 */
export function ProfileFields({ onFullNameChange }: ProfileFieldsProps) {
  const t = useTranslations("settings");
  const tProfile = useTranslations("profile");
  const { appName } = useSettings();
  const { user, updateUserPersonalization } = useUser();
  const {
    personalizationValues,
    updatePersonalizationField,
    handleSavePersonalization,
  } = useUserPersonalization(user, updateUserPersonalization, {
    onError: () => toast.error(t("profile.toasts.updateFailed")),
  });

  const savedName = user?.personalization?.name ?? "";
  const savedPreferredName = user?.personalization?.preferred_name ?? "";
  const savedRole = user?.personalization?.role ?? "";
  // "Other" picked before any text is typed.
  const [otherRolePicked, setOtherRolePicked] = useState(false);
  // A stored role outside the option list shows as "Other" with its text.
  const isOtherRole =
    otherRolePicked || (savedRole !== "" && !WORK_ROLE_VALUES.has(savedRole));

  function handleWorkRoleChange(value: string) {
    if (value === OTHER_WORK_ROLE) {
      setOtherRolePicked(true);
      // The free-text field saves the role on blur.
      updatePersonalizationField("role", "");
      return;
    }
    setOtherRolePicked(false);
    void handleSavePersonalization({ role: value });
  }

  return (
    <>
      <InputHorizontal
        title={t("profile.fullName.title")}
        description={t("profile.fullName.description")}
        center
        withLabel
        fillInput
        responsive
      >
        <BlurSaveTextField
          placeholder={t("profile.fullName.placeholder")}
          value={personalizationValues.name}
          savedValue={savedName}
          onChange={(value) => {
            updatePersonalizationField("name", value);
            onFullNameChange?.(value);
          }}
          onSave={() =>
            void handleSavePersonalization({
              name: personalizationValues.name,
            })
          }
        />
      </InputHorizontal>
      <InputHorizontal
        title={t("profile.preferredName.title")}
        description={t("profile.preferredName.description", { appName })}
        center
        withLabel
        fillInput
        responsive
      >
        <BlurSaveTextField
          placeholder={t("profile.preferredName.placeholder")}
          value={personalizationValues.preferred_name}
          savedValue={savedPreferredName}
          onChange={(value) =>
            updatePersonalizationField("preferred_name", value)
          }
          onSave={() =>
            void handleSavePersonalization({
              preferred_name: personalizationValues.preferred_name,
            })
          }
        />
      </InputHorizontal>
      <InputHorizontal
        title={t("profile.workRole.title")}
        description={t("profile.workRole.description")}
        center
        withLabel
        fillInput
        responsive
      >
        <InputSingleSelect
          value={
            isOtherRole
              ? OTHER_WORK_ROLE
              : WORK_ROLE_VALUES.has(personalizationValues.role)
                ? personalizationValues.role
                : ""
          }
          onValueChange={handleWorkRoleChange}
          placeholder={t("profile.workRole.placeholder")}
          aria-label={t("profile.workRole.title")}
          options={[
            ...WORK_ROLE_OPTIONS.map((option) => ({
              value: option.value,
              title: tProfile(`workRole.${option.labelKey}.label`),
            })),
            {
              value: OTHER_WORK_ROLE,
              title: tProfile("workRole.other.label"),
            },
          ]}
        />
      </InputHorizontal>
      {isOtherRole && (
        <InputHorizontal
          title={t("profile.workRole.other.title")}
          center
          withLabel
          fillInput
          responsive
        >
          <BlurSaveTextField
            placeholder={t("profile.workRole.other.placeholder")}
            value={personalizationValues.role}
            savedValue={savedRole}
            onChange={(value) => updatePersonalizationField("role", value)}
            onSave={() =>
              void handleSavePersonalization({
                role: personalizationValues.role,
              })
            }
          />
        </InputHorizontal>
      )}
    </>
  );
}
