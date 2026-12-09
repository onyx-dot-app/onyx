"use client";

import { Button } from "@opal/components";
import { useSalesHandoff } from "@/lib/playground-sales/hooks";
import { usePlaygroundTrial } from "@/lib/playground-trial/hooks";

/** Talk to sales at the end of the page header, for an admin; primary in the
 * trial's last days. Icon only on small screens. */
export default function TalkToSalesButton() {
  const handoff = useSalesHandoff("corner");
  const trial = usePlaygroundTrial();
  if (handoff.kind !== "panel") return null;
  const urgent = trial !== null && trial.phase !== "early";
  const { icon, label, onClick } = handoff.action;
  return (
    <Button
      icon={icon}
      prominence={urgent ? "primary" : "secondary"}
      size="md"
      responsiveHideText
      aria-label={label}
      onClick={onClick}
    >
      {label}
    </Button>
  );
}
