"use client";

import { isToday, isYesterday } from "date-fns";
import { useFormatter, useTranslations } from "next-intl";
import { Text } from "@opal/components";

/** Hides a message's footer row until the message (a `group/message`) is
 * hovered for 100ms. After the pointer leaves, the row stays for 300ms and
 * then fades out, so a short exit does not hide it. Open menus, keyboard
 * focus anywhere in the message (with no delay) and touch screens keep it
 * shown. The focus rule is written out: `group-has-[:focus-visible]` makes
 * a selector for which each focus change computes the style of the whole
 * page again. */
export const MESSAGE_FOOTER_REVEAL =
  "opacity-0 transition-opacity delay-300 duration-200 ease-out group-hover/message:opacity-100 group-hover/message:delay-100 group-hover/message:duration-150 [[class~='group/message']:has(:focus-visible)_&]:opacity-100 [[class~='group/message']:has(:focus-visible)_&]:delay-0 has-[[aria-expanded=true]]:opacity-100 no-hover:opacity-100";

interface MessageTimeProps {
  timeSent: string;
  /** Matches the row it sits in. `sm` uses the larger body font. */
  size: "xs" | "sm";
}

export default function MessageTime({ timeSent, size }: MessageTimeProps) {
  const t = useTranslations("chat.messages.messageTime");
  const format = useFormatter();
  const date = new Date(timeSent);
  if (Number.isNaN(date.getTime())) return null;

  const time = format.dateTime(date, { timeStyle: "short" });
  const label = isToday(date)
    ? time
    : isYesterday(date)
      ? t("yesterdayLabel", { time })
      : format.dateTime(date, { dateStyle: "medium", timeStyle: "short" });

  return (
    <Text
      as="p"
      font={size === "sm" ? "main-ui-body" : "secondary-body"}
      color="text-03"
      wordWrap="whitespace-nowrap"
      tooltip={format.dateTime(date, { dateStyle: "full", timeStyle: "short" })}
      data-testid="message-time"
    >
      {label}
    </Text>
  );
}
