"use client";

import { useFormatter, useTranslations } from "next-intl";
import { Badge } from "@opal/components";
import { SvgClock } from "@opal/icons";
import type { PlaygroundTrial } from "@/lib/playground-trial/types";

export interface TrialCountdownProps {
  trial: PlaygroundTrial;
}

/** The days left in the trial, amber in the last days, with the end date on
 * hover. */
export default function TrialCountdown({ trial }: TrialCountdownProps) {
  const t = useTranslations("common.playground.trial");
  const format = useFormatter();
  const date = format.dateTime(trial.trialEnd, {
    month: "short",
    day: "numeric",
  });
  const { phase, daysLeft } = trial;
  const key =
    phase === "ended" ? "ended" : phase === "today" ? "lastDay" : "daysLeft";

  return (
    <Badge
      size={6}
      icon={SvgClock}
      color={phase === "early" ? "default" : "warning"}
      title={t(`${key}.title`, { count: daysLeft })}
      tooltip={t(`${key}.tooltip`, { date })}
    />
  );
}
