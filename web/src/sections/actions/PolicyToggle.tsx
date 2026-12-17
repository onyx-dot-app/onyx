"use client";

import { useTranslations } from "next-intl";
import { PillSelector } from "@opal/components";
import { SvgCheckCircle, SvgHelpCircle, SvgSlash } from "@opal/icons";
import type { IconFunctionComponent } from "@opal/types";
import type { EffectivePolicy, PolicyValue } from "@/lib/integrations/types";

type PolicyToggleProps = {
  /** `null` presses no button, for a value that is not set. A run's Auto
   *  presses none: it is never a value that a person picks. */
  value: EffectivePolicy | null;
  disabled?: boolean;
  /** Values that stay unavailable while the other values can change. */
  disabledValues?: readonly EffectivePolicy[];
  label: string;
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

export default function PolicyToggle(props: PolicyToggleProps) {
  const options = usePolicyOptions();
  const value = props.value === "auto" ? null : props.value;

  return props.readOnly ? (
    <PillSelector
      aria-label={props.label}
      options={options}
      value={value}
      readOnly
    />
  ) : (
    <PillSelector
      aria-label={props.label}
      options={options.map((option) => ({
        ...option,
        disabled: props.disabledValues?.includes(option.value),
      }))}
      value={value}
      onChange={props.onChange}
      disabled={props.disabled}
      showLabels={props.showLabels}
    />
  );
}
