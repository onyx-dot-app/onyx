import React, { useEffect, useMemo, useRef, useState } from "react";
import { useTranslations } from "next-intl";

import {
  PacketType,
  ReasoningPacket,
} from "@/app/app/services/streamingModels";
import {
  MessageRenderer,
  FullChatState,
} from "@/lib/timeline/chat/message/messageComponents/types";
import { ThinkingBody } from "@/lib/timeline/components/bodies/ThinkingBody";
import { STEP_ICONS } from "@/lib/timeline/icons";
import {
  reasoningBody,
  reasoningPreview,
  reasoningText,
} from "@/lib/timeline/chat/renderers/reasoning/reasoningPreview";

const THINKING_MIN_DURATION_MS = 500; // 0.5 second minimum for "Thinking" state

function constructCurrentReasoningState(packets: ReasoningPacket[]) {
  const hasStart = packets.some(
    (p) => p.obj.type === PacketType.REASONING_START
  );
  const hasEnd = packets.some(
    (p) =>
      p.obj.type === PacketType.SECTION_END ||
      p.obj.type === PacketType.ERROR ||
      p.obj.type === PacketType.REASONING_DONE
  );

  return { hasStart, hasEnd, content: reasoningText(packets) };
}

export function ReasoningRenderer({
  packets,
  onComplete,
  animate,
  children,
}: React.ComponentProps<MessageRenderer<ReasoningPacket, FullChatState>>) {
  const t = useTranslations("chat.messages.timeline");
  const thinkingStatus = t("reasoning.thinking.status");
  const thoughtStatus = t("reasoning.thought.status");

  const { hasStart, hasEnd, content } = useMemo(
    () => constructCurrentReasoningState(packets),
    [packets]
  );

  const title = useMemo(
    () => reasoningPreview(content, hasEnd),
    [content, hasEnd]
  );
  const displayContent = useMemo(
    () => reasoningBody(content, hasEnd),
    [content, hasEnd]
  );

  // Track reasoning timing for minimum display duration
  const [reasoningStartTime, setReasoningStartTime] = useState<number | null>(
    null
  );
  const completionHandledRef = useRef(false);

  // Track when reasoning starts
  useEffect(() => {
    if ((hasStart || hasEnd) && reasoningStartTime === null) {
      setReasoningStartTime(Date.now());
    }
  }, [hasStart, hasEnd, reasoningStartTime]);

  // Handle reasoning completion with minimum duration
  useEffect(() => {
    if (
      !hasEnd ||
      reasoningStartTime === null ||
      completionHandledRef.current
    ) {
      return;
    }

    const complete = () => {
      if (!completionHandledRef.current) {
        completionHandledRef.current = true;
        onComplete();
      }
    };

    const elapsedTime = Date.now() - reasoningStartTime;
    const minimumThinkingDuration = animate ? THINKING_MIN_DURATION_MS : 0;

    if (elapsedTime >= minimumThinkingDuration) {
      complete();
      return;
    }

    const remainingTime = minimumThinkingDuration - elapsedTime;
    const timeout = setTimeout(complete, remainingTime);
    return () => clearTimeout(timeout);
  }, [hasEnd, reasoningStartTime, animate, onComplete]);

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
      status: title || thinkingStatus,
      // A title from the reasoning itself stays. The default turns past tense.
      doneStatus: title || thoughtStatus,
      // An opening title is the step's title, so there is nothing to open
      // until body text arrives.
      content: displayContent.trim() ? reasoningContent : null,
      expandedText: reasoningContent,
    },
  ]);
}

export default ReasoningRenderer;
