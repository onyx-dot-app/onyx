"use client";

import { useLocale, useTranslations } from "next-intl";
import { richNodes } from "@opal/utils";
import { Text } from "@opal/components";
import { messageTime } from "@opal/time";

interface MessageTimeProps {
  timeSent: string;
}

export default function MessageTime({ timeSent }: MessageTimeProps) {
  const t = useTranslations("chat.messages.messageTime");
  const locale = useLocale();
  const parts = messageTime(timeSent, locale);
  if (!parts) return null;

  const label = parts.yesterday
    ? t("yesterdayLabel", { time: parts.time })
    : parts.date
      ? t("olderLabel", { time: parts.time, date: parts.date })
      : parts.time;

  return (
    <Text
      as="p"
      font="main-ui-body"
      color="text-03"
      wordWrap="whitespace-nowrap"
      tooltip={parts.full}
      data-testid="message-time"
    >
      {richNodes(<time dateTime={parts.iso}>{label}</time>)}
    </Text>
  );
}
