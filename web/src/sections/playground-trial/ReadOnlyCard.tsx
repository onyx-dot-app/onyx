"use client";

import { useFormatter, useTranslations } from "next-intl";
import { Button, Card, ProgressBar, Text } from "@opal/components";
import { SvgEye } from "@opal/icons";
import { Section } from "@opal/layouts";
import { useSalesHandoff } from "@/lib/playground-sales/hooks";
import { daysLeftOn } from "@/lib/playground-trial/days";
import {
  usePlaygroundDeletion,
  usePlaygroundTrial,
} from "@/lib/playground-trial/hooks";

/** The read-only week at the foot of the Chats panel: how long until the
 * workspace is deleted, and the way to sales. Renders nothing otherwise. */
export default function ReadOnlyCard() {
  const t = useTranslations("common.playground.readOnly.card");
  const format = useFormatter();
  const deletion = usePlaygroundDeletion();
  const trial = usePlaygroundTrial();
  const handoff = useSalesHandoff("read-only");
  if (!deletion) return null;

  const { deleteAt, daysLeft } = deletion;
  const lastDay = daysLeft <= 1;
  const tone = lastDay ? "error" : "warning";
  const weekDays = trial ? daysLeftOn(deleteAt, trial.trialEnd) : null;
  const title =
    daysLeft <= 0 ? t("today") : daysLeft === 1 ? t("tomorrow") : t("title");

  return (
    <Card
      rounding={3}
      padding={3}
      border="solid"
      borderColor={tone}
      color={lastDay ? "status-error-00" : "status-warning-00"}
      data-testid="playground-read-only-card"
    >
      <Section alignItems="stretch" gap={0.5} height="auto">
        <Section
          flexDirection="row"
          justifyContent="start"
          gap={0.5}
          height="auto"
        >
          <SvgEye
            size={14}
            className={
              lastDay ? "stroke-status-error-05" : "stroke-status-warning-05"
            }
          />
          <Text
            font="main-ui-action"
            color={lastDay ? "status-error-05" : "status-warning-05"}
          >
            {title}
          </Text>
        </Section>
        {weekDays !== null && weekDays > 0 && (
          <ProgressBar
            value={weekDays - Math.max(0, daysLeft)}
            max={weekDays}
            color={lastDay ? "red" : "amber"}
          />
        )}
        <Text as="p" font="secondary-body" color="text-03">
          {lastDay
            ? t("deletedOn", {
                date: format.dateTime(deleteAt, { dateStyle: "medium" }),
              })
            : t("daysLeft", { count: daysLeft })}
        </Text>
        {handoff.kind === "panel" ? (
          <Button
            icon={handoff.action.icon}
            width="full"
            onClick={handoff.action.onClick}
          >
            {handoff.action.label}
          </Button>
        ) : (
          handoff.kind === "askAdmin" && (
            <Text as="p" font="secondary-body" color="text-04">
              {t("askAdmin")}
            </Text>
          )
        )}
      </Section>
    </Card>
  );
}
