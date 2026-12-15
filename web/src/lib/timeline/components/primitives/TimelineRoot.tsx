import React, { createContext, useContext } from "react";
import {
  getTimelineStyles,
  TimelineTokens,
} from "@/lib/timeline/components/primitives/tokens";

const InTimelineRootContext = createContext(false);

export interface TimelineRootProps {
  children: React.ReactNode;
  tokens?: Partial<TimelineTokens>;
  ref?: React.Ref<HTMLDivElement>;
}

/**
 * TimelineRoot provides the shared sizing contract for all timeline primitives.
 * It sets CSS variables derived from TimelineTokens so rail width, header height,
 * and padding stay consistent across the timeline. Only the outermost root
 * applies the agent message inset, so a nested root does not move its content.
 */
export function TimelineRoot({ children, tokens, ref }: TimelineRootProps) {
  const nested = useContext(InTimelineRootContext);
  return (
    <div
      ref={ref}
      className={
        nested
          ? "flex flex-col"
          : "flex flex-col ps-(--timeline-agent-message-padding-left)"
      }
      style={getTimelineStyles(tokens)}
    >
      <InTimelineRootContext.Provider value>
        {children}
      </InTimelineRootContext.Provider>
    </div>
  );
}

export default TimelineRoot;
