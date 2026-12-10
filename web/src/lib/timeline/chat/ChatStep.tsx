"use client";

import React, { useCallback } from "react";
import { StopReason } from "@/app/app/services/streamingModels";
import {
  FullChatState,
  RenderType,
} from "@/lib/timeline/chat/message/messageComponents/types";
import type { TransformedStep } from "@/lib/timeline/chat/transformers";
import {
  TimelineRendererComponent,
  TimelineRendererOutput,
} from "@/lib/timeline/chat/TimelineRendererComponent";
import { TimelineStepComposer } from "@/lib/timeline/chat/TimelineStepComposer";
import type {
  TimelineEntryStatus,
  TimelineStepPosition,
} from "@/lib/timeline/types";

export interface ChatStepProps {
  step: TransformedStep;
  status: TimelineEntryStatus;
  position: TimelineStepPosition;
  chatState: FullChatState;
  stopPacketSeen: boolean;
  stopReason?: StopReason;
  /** A short status on the step's row, such as what it waits for. */
  note?: string;
}

/**
 * One chat step on the shared run card: its tool's renderer draws the body,
 * and `RunStep` (through the composer) draws the header and status.
 */
export const ChatStep = React.memo(function ChatStep({
  step,
  status,
  position,
  chatState,
  stopPacketSeen,
  stopReason,
  note,
}: ChatStepProps) {
  const renderStep = useCallback(
    (results: TimelineRendererOutput) => (
      <TimelineStepComposer
        results={results}
        status={status}
        stepId={step.key}
        note={note}
      />
    ),
    [status, step.key, note]
  );

  return (
    <TimelineRendererComponent
      packets={step.packets}
      nestedCalls={step.nestedCalls}
      chatState={chatState}
      animate={!stopPacketSeen}
      stopPacketSeen={stopPacketSeen}
      stopReason={stopReason}
      // Every step starts closed; the run card keeps its open state.
      defaultExpanded={false}
      // Every step folds its body away: the renderer always
      // draws its full view, never a compact or masked one.
      renderTypeOverride={RenderType.FULL}
      isLastStep={position.isLast}
    >
      {renderStep}
    </TimelineRendererComponent>
  );
});

export default ChatStep;
