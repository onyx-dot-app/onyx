"use client";

import type { ReactNode } from "react";
import { useLocale, useTranslations } from "next-intl";
import { Section } from "@opal/layouts";
import { Text } from "@opal/components";
import { messageTime } from "@opal/time";
import { richNodes } from "@opal/utils";
import { cn } from "@opal/utils";
import { Hoverable } from "@opal/core";
import { MESSAGE_ACTION_SIZING } from "@/lib/chat/layout";

/** A message's time, the same for every message: the clock time, and the
 *  date for a message before today, with the full date in a tooltip. */
function MessageTime({ timeSent }: { timeSent: string }) {
  const t = useTranslations("chat.messages.messageTime");
  const locale = useLocale();
  const parts = messageTime(timeSent, locale);
  if (!parts) return null;
  return (
    <Text
      as="p"
      font="secondary-body"
      color="text-03"
      wordWrap="whitespace-nowrap"
      tooltip={parts.full}
      data-testid="message-time"
    >
      {richNodes(
        <time dateTime={parts.iso}>
          {parts.date
            ? t("label", { time: parts.time, date: parts.date })
            : parts.time}
        </time>
      )}
    </Text>
  );
}

interface MessageFooterProps {
  /** Under a reply or a notice: start. Under the user's bubble: end. */
  align?: "start" | "end";
  /** Shown on hover: before the user's actions, and last under a reply. */
  timeSent?: string;
  /** Shown at rest, as on the latest message. Else it shows while the
   *  message is hovered or holds focus. */
  alwaysShow?: boolean;
  /** After the actions, such as the sources of a reply. */
  trailing?: ReactNode;
  id?: string;
  className?: string;
  "data-testid"?: string;
  /** The message's actions. */
  children?: ReactNode;
}

/**
 * The toolbar band under every message: the user's, a reply, or a notice such
 * as an error. The band is the same for each; only its actions differ. It shows while its message, a
 * `Hoverable.Root group="message"`, is hovered or holds focus, at once and
 * with no delay; touch screens always show it.
 */
export default function MessageFooter({
  align = "start",
  timeSent,
  alwaysShow = false,
  trailing,
  id,
  className,
  "data-testid": testId,
  children,
}: MessageFooterProps) {
  // The time shows on hover only, even where the toolbar stays.
  const time = timeSent && (
    <Hoverable.Item group="message" variant="appear-on-hover">
      <MessageTime timeSent={timeSent} />
    </Hoverable.Item>
  );
  return (
    <Hoverable.Item
      group="message"
      variant="appear-on-hover"
      revealed={alwaysShow}
    >
      <Section
        flexDirection="row"
        justifyContent={align}
        alignItems="center"
        width="fit"
        height="fit"
        // The time keeps 0.5rem from the actions before it and the items after
        // it; the actions sit closer together in their own group.
        gap={2}
        id={id}
        data-testid={testId}
        // Every toolbar but the user's punches in by 0.5rem, at the line's
        // start in either direction: Section's padding is physical.
        className={cn(
          MESSAGE_ACTION_SIZING,
          // Under a reply the band sits 0.625rem lower, inside the gap to
          // the next message, which stays 4rem.
          align === "start" && "ms-2 mt-2.5 -mb-2.5",
          className
        )}
      >
        {align === "end" && time}
        {children && (
          <Section
            flexDirection="row"
            alignItems="center"
            width="fit"
            height="fit"
            gap={0.5}
          >
            {children}
          </Section>
        )}
        {trailing}
        {align === "start" && time}
      </Section>
    </Hoverable.Item>
  );
}
