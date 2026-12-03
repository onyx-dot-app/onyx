import { useMemo } from "react";
import { useTranslations } from "next-intl";

import {
  PacketType,
  ReasoningPacket,
} from "@/app/app/services/streamingModels";
import {
  MessageRenderer,
  FullChatState,
} from "@/lib/timeline/chat/message/messageComponents/types";
import {
  ThinkingBody,
  splitThinkingTitle,
} from "@/lib/timeline/components/bodies/ThinkingBody";
import { STEP_ICONS } from "@/lib/timeline/icons";
import {
  reasoningPreview,
  reasoningText,
} from "@/lib/timeline/chat/renderers/reasoning/reasoningPreview";

function constructCurrentReasoningState(packets: ReasoningPacket[]) {
  const hasStart = packets.some(
    (p) => p.obj.type === PacketType.REASONING_START
  );
  const hasEnd = packets.some(
    (p) =>
      p.obj.type === PacketType.SECTION_END ||
      p.obj.type === PacketType.ERROR ||
      // Support reasoning_done from backend
      (p.obj as any).type === PacketType.REASONING_DONE
  );

  return { hasStart, hasEnd, content: reasoningText(packets) };
}

export const ReasoningRenderer: MessageRenderer<
  ReasoningPacket,
  FullChatState
> = ({ packets, children }) => {
  const t = useTranslations("chat.messages.timeline");
  const thinkingStatus = t("reasoning.thinking.status");
  const thoughtStatus = t("reasoning.thought.status");

  const { hasStart, hasEnd, content } = useMemo(
    () => constructCurrentReasoningState(packets),
    [packets]
  );

  const { title, remainingContent } = useMemo(
    () => splitThinkingTitle(content),
    [content]
  );

  const preview = useMemo(() => reasoningPreview(content), [content]);
  const displayStatus = hasEnd
    ? title || thinkingStatus
    : preview || thinkingStatus;
  const displayContent = title ? remainingContent : content;

  if (!hasStart && !hasEnd && content.length === 0) {
    return children([
      {
        icon: STEP_ICONS.thinking,
        status: thinkingStatus,
        content: null,
      },
    ]);
  }

  const reasoningContent = (
    <ThinkingBody
      content={content}
      displayContent={displayContent}
      isStreaming={!hasEnd}
    />
  );

  return children([
    {
      icon: STEP_ICONS.thinking,
      status: displayStatus,
      // A title from the reasoning itself stays; the default turns past tense.
      doneStatus: title || thoughtStatus,
      // Nothing to open until body text arrives; a heading moves into the
      // title.
      content: displayContent.trim() ? reasoningContent : null,
      expandedText: reasoningContent,
    },
  ]);
};

export default ReasoningRenderer;
