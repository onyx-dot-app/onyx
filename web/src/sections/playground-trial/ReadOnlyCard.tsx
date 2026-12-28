"use client";

import { useFormatter, useTranslations } from "next-intl";
import { Card, ProgressBar, Text } from "@opal/components";
import { SvgEye } from "@opal/icons";
import { Section } from "@opal/layouts";
import { useSalesHandoff } from "@/lib/playground-sales/hooks";
import { salesHandoffParts } from "@/lib/playground-sales/utils";
import { usePlaygroundDeletion } from "@/lib/playground-trial/hooks";
import SalesActionButton from "@/sections/playground-sales/SalesActionButton";

// The card turns from a warning to an error once the delete is a day away.
const TONES = {
  week: {
    border: "warning",
    card: "status-warning-00",
    icon: "stroke-status-warning-05",
    text: "status-warning-05",
    bar: "amber",
  },
  urgent: {
    border: "error",
    card: "status-error-00",
    icon: "stroke-status-error-05",
    text: "status-error-05",
    bar: "red",
  },
} as const;

/** The read-only week at the foot of the Chats panel: how long until the
 * workspace is deleted, and the way to sales. Renders nothing otherwise. */
export default function ReadOnlyCard() {
  const t = useTranslations("common.playground.readOnly.card");
  const format = useFormatter();
  const deletion = usePlaygroundDeletion();
  const handoff = useSalesHandoff("read-only");
  if (!deletion) return null;

  const { deleteAt, daysLeft, weekDays } = deletion;
  const urgent = daysLeft <= 1;
  const tone = TONES[urgent ? "urgent" : "week"];
  const title =
    daysLeft <= 0 ? t("today") : daysLeft === 1 ? t("tomorrow") : t("title");
  const { text, action } = salesHandoffParts(
    urgent
      ? t("deletedOn", {
          date: format.dateTime(deleteAt, { dateStyle: "medium" }),
        })
      : t("daysLeft", { count: daysLeft }),
    handoff
  );

  return (
    <Card
      rounding={3}
      padding={3}
      border="solid"
      borderColor={tone.border}
      color={tone.card}
      data-testid="playground-read-only-card"
    >
      <Section alignItems="stretch" gap={0.5} height="auto">
        <Section
          flexDirection="row"
          justifyContent="start"
          gap={0.5}
          height="auto"
        >
          <SvgEye size={14} className={tone.icon} />
          <Text font="main-ui-action" color={tone.text}>
            {title}
          </Text>
        </Section>
        {weekDays !== null && weekDays > 0 && (
          <ProgressBar
            value={weekDays - Math.max(0, daysLeft)}
            max={weekDays}
            color={tone.bar}
          />
        )}
        <Text as="p" font="secondary-body" color="text-03">
          {text}
        </Text>
        {action && (
          <SalesActionButton
            action={action}
            prominence="primary"
            size="md"
            width="full"
          />
        )}
      </Section>
    </Card>
  );
}
