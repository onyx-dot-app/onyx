"use client";

import { useState } from "react";
import { useTranslations } from "next-intl";
import { useFormikContext } from "formik";
import { Button, Dropdown, type DropdownMenuItem } from "@opal/components";
import { SvgBracketCurly } from "@opal/icons";
import {
  USER_DIRECTORY_PLACEHOLDERS,
  USER_IDENTITY_PLACEHOLDERS,
  UserPlaceholder,
  userPlaceholderToken,
} from "@/lib/agents/userPlaceholders";

interface InsertUserVariableMenuProps {
  fieldName: string;
}

export default function InsertUserVariableMenu({
  fieldName,
}: InsertUserVariableMenuProps) {
  const t = useTranslations("agents");
  const [open, setOpen] = useState(false);
  const { setFieldValue, values } = useFormikContext<Record<string, unknown>>();

  function insertToken(key: string) {
    const token = userPlaceholderToken(key);
    const textarea = document.getElementById(fieldName);

    // A prompt field is not a textarea; the token goes after its text.
    if (textarea instanceof HTMLTextAreaElement) {
      const start = textarea.selectionStart ?? textarea.value.length;
      const end = textarea.selectionEnd ?? textarea.value.length;
      const next =
        textarea.value.slice(0, start) + token + textarea.value.slice(end);
      setFieldValue(fieldName, next);
      // Restore focus and place the caret right after the inserted token, once
      // the controlled value has been applied.
      requestAnimationFrame(() => {
        textarea.focus();
        const caret = start + token.length;
        textarea.setSelectionRange(caret, caret);
      });
    } else {
      const current = String(values[fieldName] ?? "");
      setFieldValue(fieldName, current + token);
    }
  }

  function toItem(placeholder: UserPlaceholder): DropdownMenuItem {
    return {
      kind: "action",
      id: placeholder.key,
      icon: SvgBracketCurly,
      title: placeholder.label,
      description: userPlaceholderToken(placeholder.key),
      onSelect: () => insertToken(placeholder.key),
    };
  }

  return (
    <Dropdown open={open} onOpenChange={setOpen}>
      <Dropdown.Trigger asChild>
        <Button
          prominence="internal"
          size="xs"
          icon={SvgBracketCurly}
          tooltip={t("userVariables.insert.tooltip")}
          aria-label={t("userVariables.insert.tooltip")}
        />
      </Dropdown.Trigger>
      <Dropdown.Data
        label={t("userVariables.insert.tooltip")}
        items={[
          ...USER_DIRECTORY_PLACEHOLDERS.map(toItem),
          ...USER_IDENTITY_PLACEHOLDERS.map(toItem),
        ]}
      />
    </Dropdown>
  );
}
