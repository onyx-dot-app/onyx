"use client";

import type { Ref } from "react";
import { useTranslations } from "next-intl";
import { Button, InputTypeIn } from "@opal/components";
import { SvgEdit, SvgRefreshCw } from "@opal/icons";
import { InputErrorText, Section } from "@opal/layouts";
import { IconLoader } from "@opal/loaders";

/** `editing`: the user types the URL, and it is no other URL than the one
 * that a check passed, if any. `checked`: a check passed, and the URL shows
 * read-only. `changed`: the user typed another URL than the checked one.
 * `checking`: Onyx checks it. */
export type IntegrationUrlState =
  | "editing"
  | "checked"
  | "changed"
  | "checking";

export interface IntegrationUrlInputProps {
  value: string;
  onChange: (value: string) => void;
  state: IntegrationUrlState;
  /** The pencil of a checked URL, or a click on it. */
  onEdit: () => void;
  /** The refresh icon, or Enter while the user edits the URL. */
  onCheck: () => void;
  /** Escape while the user edits the URL. */
  onCancel?: () => void;
  onBlur?: () => void;
  disabled?: boolean;
  error?: string;
  /** The accessible name of the input. */
  label?: string;
  placeholder?: string;
  ref?: Ref<HTMLInputElement>;
}

/** A URL that Onyx checks before it uses it: read-only with a pencil once a
 * check passes, then a refresh icon that checks the edited URL again.
 * `useIntegrationUrlCheck` gives its props. */
export default function IntegrationUrlInput({
  value,
  onChange,
  state,
  onEdit,
  onCheck,
  onCancel,
  onBlur,
  disabled = false,
  error,
  label,
  placeholder,
  ref,
}: IntegrationUrlInputProps) {
  const t = useTranslations("admin.integrations.add");
  const editable = state === "editing" || state === "changed";
  return (
    <Section gap={0.5} alignItems="stretch" height="auto">
      <InputTypeIn
        ref={ref}
        aria-label={label}
        placeholder={placeholder}
        value={value}
        variant={
          disabled
            ? "disabled"
            : state === "checked" || state === "checking"
              ? "readOnly"
              : "primary"
        }
        rightChildren={
          state === "checking" ? (
            <IconLoader size={16} aria-label={t("detecting")} />
          ) : state === "checked" ? (
            <Button
              type="button"
              size="sm"
              prominence="tertiary"
              icon={SvgEdit}
              disabled={disabled}
              tooltip={t("editUrl")}
              tooltipSide="start"
              aria-label={t("editUrl")}
              onClick={(event) => {
                event.stopPropagation();
                onEdit();
              }}
            />
          ) : state === "changed" ? (
            <Button
              type="button"
              size="sm"
              prominence="tertiary"
              icon={SvgRefreshCw}
              disabled={disabled}
              tooltip={t("checkAgain")}
              tooltipSide="start"
              aria-label={t("checkAgain")}
              onClick={(event) => {
                event.stopPropagation();
                onCheck();
              }}
            />
          ) : undefined
        }
        onChange={(event) => onChange(event.target.value)}
        onClick={state === "checked" && !disabled ? onEdit : undefined}
        onBlur={onBlur}
        onKeyDown={(event) => {
          // An IME's keys pick a candidate, not the check.
          if (!editable || disabled || event.nativeEvent.isComposing) return;
          if (event.key === "Escape") onCancel?.();
          if (event.key !== "Enter") return;
          event.preventDefault();
          onCheck();
        }}
      />
      {error && <InputErrorText type="error">{error}</InputErrorText>}
    </Section>
  );
}
