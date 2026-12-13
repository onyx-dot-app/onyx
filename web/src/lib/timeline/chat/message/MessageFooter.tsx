"use client";

import type { ReactNode } from "react";
import { Section } from "@opal/layouts";
import { cn } from "@opal/utils";
import MessageTime from "@/lib/timeline/chat/message/MessageTime";
import { Hoverable } from "@opal/core";
import { MESSAGE_ACTION_SIZING } from "@/lib/chat/layout";

interface MessageFooterProps {
  /** Under a reply or a notice: start. Under the user's bubble: end. */
  align?: "start" | "end";
  /** Shown after the actions, when the message has one. */
  timeSent?: string;
  /** Shown at rest, as on the latest message. Else it shows while the
   *  message is hovered or holds focus. */
  alwaysShow?: boolean;
  /** After the time, such as the sources of a reply. */
  trailing?: ReactNode;
  id?: string;
  className?: string;
  "data-testid"?: string;
  /** The message's actions. */
  children?: ReactNode;
}

/**
 * The toolbar band under every message: the user's, a reply, or a notice such
 * as an error. The band is the same for each; only its actions differ, and
 * the time follows them. It shows while its message, a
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
        gap={0.5}
        id={id}
        data-testid={testId}
        className={cn(MESSAGE_ACTION_SIZING, className)}
      >
        {children}
        {timeSent && (
          <div className="shrink-0 px-1">
            <MessageTime timeSent={timeSent} />
          </div>
        )}
        {trailing}
      </Section>
    </Hoverable.Item>
  );
}
