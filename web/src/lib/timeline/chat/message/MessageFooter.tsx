"use client";

import type { ReactNode } from "react";
import { useLocale, useTranslations } from "next-intl";
import { Section } from "@opal/layouts";
import { Text, Hoverable } from "@opal/components";
import { messageTime } from "@opal/time";
import { richNodes } from "@opal/utils";
import { cn } from "@opal/utils";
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
      {/* The time's own inset: 0.25rem each side, so that alone in the band
          its text starts on the rail of the action icons. */}
      <Section padding={[0, 1]} width="fit" height="fit">
        <MessageTime timeSent={timeSent} />
      </Section>
    </Hoverable.Item>
  );
  return (
    <Hoverable.Item
      group="message"
      variant="appear-on-hover"
      revealed={alwaysShow}
    >
      {/* Under a reply or a notice the band keeps 0.5rem from the line's
          start, with a logical class: Section's padding is physical. It also
          shows 0.625rem lower, inside the gap to the next message. A
          translate leaves the layout, so the band takes 2rem and messages
          stay 4rem apart, as under the user's message. */}
      <div className={cn("w-fit", align === "start" && "ps-2 translate-y-2.5")}>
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
          className={cn(MESSAGE_ACTION_SIZING, className)}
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
      </div>
    </Hoverable.Item>
  );
}
