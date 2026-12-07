"use client";

import { useState } from "react";
import { useTranslations } from "next-intl";
import { Button, InputTypeIn } from "@opal/components";
import { SvgArrowUp } from "@opal/icons";
import { useNavigation } from "@opal/navigation";
import { SEARCH_PARAM_NAMES } from "@/app/app/services/searchParams";
import { useSettings } from "@/lib/settings/hooks";

interface MemoryEditInputProps {
  /** The memory file the request is about; null for memory in general. */
  path: string | null;
  /** Called before the chat opens, e.g. to close a modal. */
  onSend?: () => void;
}

/** A request to change memory. Sending opens a new chat that sends it at
 * once, since only a chat changes memory. */
export default function MemoryEditInput({
  path,
  onSend,
}: MemoryEditInputProps) {
  const t = useTranslations("settings.memory");
  const navigation = useNavigation();
  const { appName } = useSettings();
  const [request, setRequest] = useState("");

  function send() {
    const text = request.trim();
    if (!text) return;
    const prefix = path ? t("editPrompt.file", { path }) : t("editPrompt.any");
    const params = new URLSearchParams({
      [SEARCH_PARAM_NAMES.USER_PROMPT]: `${prefix}${text}`,
      [SEARCH_PARAM_NAMES.SEND_ON_LOAD]: "true",
    });
    onSend?.();
    navigation.go(`/app?${params.toString()}`);
  }

  return (
    <InputTypeIn
      aria-label={t("editInput.placeholder", { appName })}
      placeholder={t("editInput.placeholder", { appName })}
      value={request}
      onChange={(event) => setRequest(event.target.value)}
      onKeyDown={(event) => {
        if (event.key === "Enter") send();
      }}
      rightChildren={
        <Button
          icon={SvgArrowUp}
          prominence="tertiary"
          size="sm"
          aria-label={t("editInput.send")}
          disabled={!request.trim()}
          onClick={send}
        />
      }
    />
  );
}
