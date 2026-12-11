import { type ComponentProps, useMemo } from "react";
import { useTranslations } from "next-intl";
import type { Packet } from "@/app/app/services/streamingModels";
import { MessageRenderer } from "@/lib/timeline/chat/message/messageComponents/types";
import { failedProgramDelta } from "@/lib/timeline/chat/packetHelpers";
import { SandboxCallError } from "@/lib/timeline/chat/renderers/sandbox/sandboxCall";
import { STEP_ICONS } from "@/lib/timeline/icons";

type CodeModeRendererProps = ComponentProps<MessageRenderer<Packet, {}>>;

/**
 * A code mode program that failed before it made a call. A program's calls
 * are its steps, so this is the only step a program itself gets.
 */
export function CodeModeRenderer({ packets, children }: CodeModeRendererProps) {
  const t = useTranslations("chat.messages.timeline");
  const error = useMemo(
    () => packets.map(failedProgramDelta).findLast(Boolean)?.error ?? null,
    [packets]
  );

  return children([
    {
      icon: STEP_ICONS.execute,
      status: t("codeMode.failed.status"),
      content: error ? <SandboxCallError error={error} /> : null,
    },
  ]);
}

export default CodeModeRenderer;
