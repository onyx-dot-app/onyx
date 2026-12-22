"use client";

import { Text } from "@opal/components";
import { Section } from "@opal/layouts";
import { useTranslations } from "next-intl";

/** Marks the end of a response that summarized the chat's older messages.
 * Messages after it continue from the summary. */
export function ContextCompactedDivider() {
  const t = useTranslations("chat.messages.agentMessage.contextCompacted");
  const label = t("text");
  // The top padding comes after the answer's action row and the bottom one
  // before the chat's message gap, so the label sits as far from the answer
  // above as from the message below, like two messages.
  return (
    <Section
      role="separator"
      aria-label={label}
      data-testid="context-compacted-divider"
      flexDirection="row"
      alignItems="center"
      height="fit"
      gap={3}
      padding={[8, 0]}
    >
      <span aria-hidden className="h-px flex-1 bg-border-01" />
      <Text font="secondary-body" color="text-03">
        {label}
      </Text>
      <span aria-hidden className="h-px flex-1 bg-border-01" />
    </Section>
  );
}
