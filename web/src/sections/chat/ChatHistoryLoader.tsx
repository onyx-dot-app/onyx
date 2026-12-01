"use client";

import { useTranslations } from "next-intl";
import { ShadowDiv } from "@opal/components";
import { Section } from "@opal/layouts";
import { ChatMessageLoader } from "@opal/loaders";
import { cn } from "@opal/utils";

export interface ChatHistoryLoaderProps {
  /** The column's width cap. */
  className?: string;
}

/**
 * A conversation's shape while a chat loads, from the top down like a real
 * chat. More turns than fit, so it fills any height; the ones that overflow
 * are clipped (not scrollable) and fade out at the bottom. Fills its parent's
 * height.
 */
export default function ChatHistoryLoader({
  className,
}: ChatHistoryLoaderProps) {
  const t = useTranslations("chat.app");
  return (
    <ShadowDiv
      role="status"
      aria-label={t("firstOpenLoader.ariaLabel")}
      variant="mask"
      shadowDirection="bottom-only"
      containerClassName={cn("w-full flex-1", className)}
      className="flex-1 min-h-0 overflow-y-hidden"
    >
      <Section gap={12} height="fit">
        {Array.from({ length: 8 }, (_, turn) => (
          <Section key={turn} gap={12} height="fit">
            <ChatMessageLoader orientation="end" />
            <ChatMessageLoader orientation="start" />
          </Section>
        ))}
      </Section>
    </ShadowDiv>
  );
}
