"use client";

import { useTranslations } from "next-intl";
import { MessageCard } from "@opal/components";
import { SvgSparkle } from "@opal/icons";
import type { GuidedAgentEditing } from "@/lib/playground-onboarding/hooks";

interface GuidedAgentNoteProps {
  guided: GuidedAgentEditing;
}

/** At the top of the agent editor filled from a template: what was filled in
 * and what is left to do. */
export default function GuidedAgentNote({ guided }: GuidedAgentNoteProps) {
  const t = useTranslations("onboarding.playground.guidedAgent.editor");
  const name = guided.template.name;
  return (
    <MessageCard
      variant="info"
      icon={SvgSparkle}
      title={t("guide.title", { name })}
      description={
        guided.backFromDocumentSet
          ? t("kept.description")
          : t(`guide.description.${guided.useCase}`, { name })
      }
    />
  );
}
