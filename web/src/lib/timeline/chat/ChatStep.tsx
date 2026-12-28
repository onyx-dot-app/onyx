"use client";

import React from "react";
import { StopReason } from "@/app/app/services/streamingModels";
import {
  FullChatState,
  RenderType,
} from "@/lib/timeline/chat/message/messageComponents/types";
import type { TransformedStep } from "@/lib/timeline/chat/transformers";
import { TimelineRendererComponent } from "@/lib/timeline/chat/TimelineRendererComponent";
import type {
  TimelineEntryStatus,
  TimelineStepPosition,
  StepNote,
} from "@/lib/timeline/types";

export interface ChatStepProps {
  step: TransformedStep;
  status: TimelineEntryStatus;
  position: TimelineStepPosition;
  chatState: FullChatState;
  stopPacketSeen: boolean;
  stopReason?: StopReason;
  /** A short status on the step's row, such as what it waits for. */
  note?: StepNote;
  /** The step's title while it waits or stopped: the call's name as its
   *  request names it. */
  neutralTitle?: string;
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
  neutralTitle,
}: ChatStepProps) {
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
      stepStatus={status}
      stepNote={note}
      stepNeutralTitle={neutralTitle}
      stepId={step.key}
    />
  );
});

export default ChatStep;
