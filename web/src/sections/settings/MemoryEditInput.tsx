"use client";

import { useTranslations } from "next-intl";
import { useNavigation } from "@opal/navigation";
import { SEARCH_PARAM_NAMES } from "@/app/app/services/searchParams";
import { useSettings } from "@/lib/settings/hooks";
import BaseInputBar from "@/sections/input/BaseInputBar";

interface MemoryEditInputProps {
  /** Called before the chat opens, e.g. to close a modal. */
  onSend?: () => void;
}

/** A request to change memory, in the chat input's own shell. Sending opens
 * a new chat that sends it at once, since only a chat changes memory. */
export default function MemoryEditInput({ onSend }: MemoryEditInputProps) {
  const t = useTranslations("settings.memory");
  const navigation = useNavigation();
  const { appName } = useSettings();

  function send(message: string) {
    const text = message.trim();
    if (!text) return false;
    const params = new URLSearchParams({
      [SEARCH_PARAM_NAMES.USER_PROMPT]: `${t("editPrompt")}${text}`,
      [SEARCH_PARAM_NAMES.SEND_ON_LOAD]: "true",
    });
    onSend?.();
    navigation.go(`/app?${params.toString()}`);
    return true;
  }

  return (
    <BaseInputBar
      onSubmit={send}
      isRunning={false}
      placeholder={t("editInput.placeholder", { appName })}
    />
  );
}
