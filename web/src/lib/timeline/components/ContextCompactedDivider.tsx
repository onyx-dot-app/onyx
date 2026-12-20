"use client";

import { Text } from "@opal/components";
import { SvgFold } from "@opal/icons";
import { Section } from "@opal/layouts";
import { useTranslations } from "next-intl";

/** Marks the end of a response that summarized the chat's older messages.
 * Messages after it continue from the summary. */
export function ContextCompactedDivider() {
  const t = useTranslations("chat.messages.agentMessage.contextCompacted");
  const label = t("text");
  return (
    <Section
      role="separator"
      aria-label={label}
      data-testid="context-compacted-divider"
      flexDirection="row"
      alignItems="center"
      height="fit"
      gap={3}
      padding={[3, 0]}
    >
      <span aria-hidden className="h-px flex-1 bg-border-01" />
      <Section
        flexDirection="row"
        alignItems="center"
        width="fit"
        height="fit"
        gap={0.5}
      >
        <SvgFold aria-hidden className="h-4 w-4 shrink-0 stroke-text-03" />
        <Text font="secondary-body" color="text-03">
          {label}
        </Text>
      </Section>
      <span aria-hidden className="h-px flex-1 bg-border-01" />
    </Section>
  );
}
