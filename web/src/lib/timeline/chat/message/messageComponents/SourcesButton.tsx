"use client";

import { useTranslations } from "next-intl";
import { StreamingCitation } from "@/app/app/services/streamingModels";
import { OnyxDocument } from "@/lib/search/types";
import { RIGHT_PANEL_SOURCES_TAB } from "@/lib/chat/rightPanel";
import { documentIcon } from "@/refresh-components/WebResultIcon";
import { useSourcesToggle } from "@/sections/chat/SourcesPanel";
import { panelContentDomId } from "@/sections/output-panel/PanelTabStrip";
import { SelectButton } from "@opal/components";

interface SourcesButtonProps {
  nodeId: number;
  citations: StreamingCitation[];
  documentMap: Map<string, OnyxDocument>;
}

/** Opens or closes the Sources panel for one answer. */
export default function SourcesButton({
  nodeId,
  citations,
  documentMap,
}: SourcesButtonProps) {
  const t = useTranslations("chat.messages");
  const { shown, toggle } = useSourcesToggle(nodeId);
  // The first cited document's icon, else the first found document's
  const lead =
    citations
      .map((citation) => documentMap.get(citation.document_id))
      .find((document) => document !== undefined) ??
    documentMap.values().next().value;
  if (!nodeId || !lead) return null;

  return (
    <SelectButton
      variant="select-heavy"
      size="md"
      labelFont="secondary-action"
      icon={documentIcon(lead)}
      aria-expanded={shown}
      aria-controls={
        shown ? panelContentDomId(RIGHT_PANEL_SOURCES_TAB) : undefined
      }
      onClick={toggle}
    >
      {t("toolbar.sourcesTag.label")}
    </SelectButton>
  );
}
