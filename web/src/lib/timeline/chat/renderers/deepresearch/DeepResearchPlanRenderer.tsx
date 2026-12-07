import React, { useCallback, useMemo } from "react";
import { useTranslations } from "next-intl";
import { STEP_ICONS } from "@/lib/timeline/icons";

import {
  DeepResearchPlanPacket,
  PacketType,
} from "@/app/app/services/streamingModels";
import {
  MessageRenderer,
  FullChatState,
} from "@/lib/timeline/chat/message/messageComponents/types";
import { isToolComplete } from "@/lib/timeline/chat/message/messageComponents/toolDisplayHelpers";
import MinimalMarkdown from "@/components/chat/MinimalMarkdown";
import ExpandableTextDisplay from "@/refresh-components/texts/ExpandableTextDisplay";
import {
  mutedTextMarkdownComponents,
  collapsedMarkdownComponents,
} from "@/lib/timeline/components/bodies/markdownComponents";

/**
 * Renderer for deep research plan packets.
 * Streams the research plan content with a list icon.
 */
export function DeepResearchPlanRenderer({
  packets,
  stopPacketSeen,
  children,
}: React.ComponentProps<
  MessageRenderer<DeepResearchPlanPacket, FullChatState>
>) {
  const t = useTranslations("chat.messages.timeline");
  const isComplete = isToolComplete(packets);

  const fullContent = useMemo(
    () =>
      packets
        .map((packet) => {
          if (packet.obj.type === PacketType.DEEP_RESEARCH_PLAN_DELTA) {
            return packet.obj.content;
          }
          return "";
        })
        .join(""),
    [packets]
  );

  const statusText = t("deepResearchPlan.generating.status");
  const doneStatusText = t("deepResearchPlan.generated.status");

  // Markdown renderer callback for ExpandableTextDisplay
  // Uses collapsed components (no spacing) in collapsed view, normal spacing in expanded modal
  const renderMarkdown = useCallback(
    (text: string, isExpanded: boolean) => (
      <MinimalMarkdown
        content={text}
        components={
          isExpanded ? mutedTextMarkdownComponents : collapsedMarkdownComponents
        }
      />
    ),
    []
  );

  const planContent = (
    <ExpandableTextDisplay
      title={t("deepResearchPlan.expandable.title")}
      content={fullContent}
      renderContent={renderMarkdown}
      isStreaming={!isComplete && !stopPacketSeen}
    />
  );

  return children([
    {
      icon: STEP_ICONS.thinking,
      status: statusText,
      doneStatus: doneStatusText,
      // Nothing to open until the plan's first words arrive.
      content: fullContent ? planContent : null,
    },
  ]);
}
