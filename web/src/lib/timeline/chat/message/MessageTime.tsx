"use client";

import { isToday, isYesterday } from "date-fns";
import { useFormatter, useTranslations } from "next-intl";
import { richNodes } from "@opal/utils";
import { Text } from "@opal/components";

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
      {richNodes(<time dateTime={date.toISOString()}>{label}</time>)}
    </Text>
  );
}
