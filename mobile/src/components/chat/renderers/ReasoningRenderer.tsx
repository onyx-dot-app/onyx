import { useEffect, useMemo, useRef } from "react";
import { View } from "react-native";

import { getGroupKey } from "@/chat/messageProcessor";
import { Packet } from "@/chat/streamingModels";
import {
  constructCurrentReasoningState,
  extractFirstParagraph,
} from "@/chat/timeline/reasoningState";
import { timelineTokens } from "@/components/chat/timeline/primitives/timelineTokens";
import { ReasoningTextWindow } from "@/components/chat/timeline/ReasoningTextWindow";
import SvgCircle from "@/icons/circle";

import type { FullChatState, MessageRenderer } from "./timelineContract";

const THINKING_MIN_DURATION_MS = 500;
const THINKING_STATUS = "Thinking";

const bodyStyle = { paddingLeft: timelineTokens.timelineCommonTextPadding };

export const ReasoningRenderer: MessageRenderer<Packet, FullChatState> = ({
  packets,
  state,
  onComplete,
  animate,
  children,
}) => {
  const { hasStart, hasEnd, content } = useMemo(
    () => constructCurrentReasoningState(packets),
    [packets],
  );
  const { title, remainingContent } = useMemo(
    () => extractFirstParagraph(content),
    [content],
  );

  // `||`, not `??`: an empty heading ("# " alone) extracts as "" and must still fall back.
  const displayStatus = title || THINKING_STATUS;
  const displayContent = title ? remainingContent : content;

  const openFullText = state.openFullText;
  const firstPacket = packets[0];
  const handleExpand =
    openFullText && firstPacket
      ? () => openFullText(getGroupKey(firstPacket))
      : undefined;

  const startTimeRef = useRef<number | null>(null);
  const timeoutRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const completionHandledRef = useRef(false);

  useEffect(() => {
    if (startTimeRef.current === null && (hasStart || hasEnd)) {
      startTimeRef.current = Date.now();
    }
    if (
      !hasEnd ||
      startTimeRef.current === null ||
      completionHandledRef.current
    ) {
      return;
    }
    completionHandledRef.current = true;

    const minimumThinkingDuration = animate ? THINKING_MIN_DURATION_MS : 0;
    const elapsedTime = Date.now() - startTimeRef.current;
    if (elapsedTime >= minimumThinkingDuration) {
      onComplete();
      return;
    }
    timeoutRef.current = setTimeout(
      onComplete,
      minimumThinkingDuration - elapsedTime,
    );
  }, [hasStart, hasEnd, animate, onComplete]);

  useEffect(
    () => () => {
      if (timeoutRef.current) {
        clearTimeout(timeoutRef.current);
      }
    },
    [],
  );

  if (!hasStart && !hasEnd && content.length === 0) {
    return children([
      {
        icon: SvgCircle,
        status: THINKING_STATUS,
        content: <></>,
        noPaddingRight: true,
      },
    ]);
  }

  return children([
    {
      icon: SvgCircle,
      status: displayStatus,
      content: (
        <View style={bodyStyle}>
          <ReasoningTextWindow
            displayContent={displayContent}
            isStreaming={!hasEnd}
            onExpand={handleExpand}
          />
        </View>
      ),
      noPaddingRight: true,
    },
  ]);
};

export default ReasoningRenderer;
