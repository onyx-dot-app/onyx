"use client";

import React, { useState, useCallback, JSX } from "react";
import type { NestedCall } from "@/lib/timeline/chat/packetHelpers";
import { Packet, StopReason } from "@/app/app/services/streamingModels";
import {
  FullChatState,
  RenderType,
  RendererResult,
  RendererOutput,
} from "@/lib/timeline/chat/message/messageComponents/types";
import { findRenderer } from "@/lib/timeline/chat/message/messageComponents/renderMessageComponent";
import { TimelineStepComposer } from "@/lib/timeline/chat/TimelineStepComposer";
import type { TimelineEntryStatus, StepNote } from "@/lib/timeline/types";

/** Extended result that includes collapse state */
export interface TimelineRendererResult extends RendererResult {
  /** Current expanded state */
  isExpanded: boolean;
  /** Toggle callback */
  onToggle: () => void;
  /** Current render type */
  renderType: RenderType;
  /** Whether this is the last step (passed through from props) */
  isLastStep: boolean;
  /** Hover state from parent */
  isHover: boolean;
  /** Whether parent should wrap with RunStep or render raw content */
  timelineLayout: "timeline" | "content";
}

export type TimelineRendererOutput = TimelineRendererResult[];

export interface TimelineRendererComponentProps {
  /** The step's own packets, without the packets of nested calls */
  packets: Packet[];
  /** Tool calls nested under the step, ordered by sub_turn_index */
  nestedCalls: NestedCall[];
  /** Chat state for rendering */
  chatState: FullChatState;
  /** Whether to animate streaming */
  animate: boolean;
  /** Whether stop packet has been seen */
  stopPacketSeen: boolean;
  /** Reason for stopping */
  stopReason?: StopReason;
  /** Initial expanded state */
  defaultExpanded?: boolean;
  /** Whether this is the last step in the timeline (for connector line decisions) */
  isLastStep?: boolean;
  /** Hover state from parent component */
  isHover?: boolean;
  /** Override render type (if not set, derives from defaultExpanded) */
  renderTypeOverride?: RenderType;
  /** The step's status, which decides its row's title and icon. Without a
   *  render function, the results render as the step's rows with it. */
  stepStatus?: TimelineEntryStatus;
  /** A short status on the step's first row, such as what it waits for. */
  stepNote?: StepNote;
  /** The step's title while it waits or stopped: the call's name as its
   *  request names it. */
  stepNeutralTitle?: string;
  /** The step's key: its rows keep their open state in the run card. */
  stepId?: string;
  /** Renders the results some other way than as the step's rows. */
  children?: (result: TimelineRendererOutput) => JSX.Element;
}

// Custom comparison function to prevent unnecessary re-renders
// Only re-render if meaningful changes occur
function arePropsEqual(
  prev: TimelineRendererComponentProps,
  next: TimelineRendererComponentProps
): boolean {
  return (
    prev.packets === next.packets &&
    prev.nestedCalls === next.nestedCalls &&
    prev.stopPacketSeen === next.stopPacketSeen &&
    prev.stopReason === next.stopReason &&
    prev.animate === next.animate &&
    prev.isLastStep === next.isLastStep &&
    prev.isHover === next.isHover &&
    prev.defaultExpanded === next.defaultExpanded &&
    prev.renderTypeOverride === next.renderTypeOverride &&
    prev.stepStatus === next.stepStatus &&
    prev.stepNote === next.stepNote &&
    prev.stepNeutralTitle === next.stepNeutralTitle &&
    prev.stepId === next.stepId
    // Skipping chatState (memoized upstream) and children (inline)
  );
}

export const TimelineRendererComponent = React.memo(
  function TimelineRendererComponent({
    packets,
    nestedCalls,
    chatState,
    animate,
    stopPacketSeen,
    stopReason,
    defaultExpanded = true,
    isLastStep,
    isHover = false,
    renderTypeOverride,
    stepStatus,
    stepNote,
    stepNeutralTitle,
    stepId,
    children,
  }: TimelineRendererComponentProps) {
    const render =
      children ??
      ((results: TimelineRendererOutput) => (
        <TimelineStepComposer
          results={results}
          status={stepStatus}
          note={stepNote}
          neutralTitle={stepNeutralTitle}
          stepId={stepId}
        />
      ));
    const [isExpanded, setIsExpanded] = useState(defaultExpanded);
    const handleToggle = useCallback(() => setIsExpanded((prev) => !prev), []);
    const RendererFn = findRenderer({ packets });
    const renderType =
      renderTypeOverride ?? (isExpanded ? RenderType.FULL : RenderType.COMPACT);

    if (!RendererFn) {
      return render([
        {
          icon: null,
          status: null,
          content: <></>,
          supportsCollapsible: false,
          timelineLayout: "timeline",
          isExpanded,
          onToggle: handleToggle,
          renderType,
          isLastStep: isLastStep ?? true,
          isHover,
        },
      ]);
    }

    const enhanceResult = (result: RendererResult): TimelineRendererResult => ({
      ...result,
      isExpanded,
      onToggle: handleToggle,
      renderType,
      isLastStep: isLastStep ?? true,
      isHover,
      timelineLayout: result.timelineLayout ?? "timeline",
    });

    return (
      <RendererFn
        packets={packets}
        nestedCalls={nestedCalls}
        state={chatState}
        onComplete={() => {}}
        animate={animate}
        renderType={renderType}
        stopPacketSeen={stopPacketSeen}
        stopReason={stopReason}
        isLastStep={isLastStep}
        isHover={isHover}
      >
        {(rendererOutput: RendererOutput) =>
          render(rendererOutput.map((result) => enhanceResult(result)))
        }
      </RendererFn>
    );
  },
  arePropsEqual
);
