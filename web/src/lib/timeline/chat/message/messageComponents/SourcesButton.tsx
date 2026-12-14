"use client";

import { useCallback } from "react";
import { useTranslations } from "next-intl";
import { StreamingCitation } from "@/app/app/services/streamingModels";
import { OnyxDocument } from "@/lib/search/types";
import {
  useChatSessionStore,
  useSourcesShown,
  useSelectedNodeForDocDisplay,
} from "@/app/app/stores/useChatSessionStore";
import { RIGHT_PANEL_SOURCES_TAB } from "@/lib/chat/rightPanel";
import { documentIcon } from "@/refresh-components/WebResultIcon";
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
  const sourcesPanelVisible = useSourcesShown();
  const selectedMessageForDocDisplay = useSelectedNodeForDocDisplay();
  const updateCurrentRightPanel = useChatSessionStore(
    (state) => state.updateCurrentRightPanel
  );
  const updateCurrentSelectedNodeForDocDisplay = useChatSessionStore(
    (state) => state.updateCurrentSelectedNodeForDocDisplay
  );
  // The first cited document's icon, else the first found document's
  const lead =
    citations
      .map((citation) => documentMap.get(citation.document_id))
      .find((document) => document !== undefined) ??
    documentMap.values().next().value;
  const shown = selectedMessageForDocDisplay === nodeId && sourcesPanelVisible;

  const handleSourceClick = useCallback(() => {
    // Closing keeps the answer selected, so opening it again keeps its filters
    if (shown) {
      updateCurrentRightPanel({ type: "hideSources" });
    } else {
      updateCurrentSelectedNodeForDocDisplay(nodeId);
      updateCurrentRightPanel({
        type: "showTab",
        tabId: RIGHT_PANEL_SOURCES_TAB,
      });
    }
  }, [
    nodeId,
    shown,
    updateCurrentRightPanel,
    updateCurrentSelectedNodeForDocDisplay,
  ]);

  if (!nodeId || !lead) return null;

  return (
    <SelectButton
      size="sm"
      labelFont="main-ui-body"
      icon={documentIcon(lead)}
      aria-expanded={shown}
      aria-controls={
        shown ? panelContentDomId(RIGHT_PANEL_SOURCES_TAB) : undefined
      }
      onClick={handleSourceClick}
    >
      {t("toolbar.sourcesTag.label")}
    </SelectButton>
  );
}
