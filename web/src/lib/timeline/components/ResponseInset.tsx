import React from "react";
import { TimelineRoot } from "@/lib/timeline/components/primitives/TimelineRoot";

export interface ResponseInsetProps {
  children?: React.ReactNode;
}

/**
 * A punched-in item of a response: answer text, an image, a card, a toolbar.
 * Every punched-in item moves in by the same 0.75rem; a run card, a question
 * card or a bordered notice sits at the response's edge instead.
 */
export function ResponseInset({ children }: ResponseInsetProps) {
  return (
    <TimelineRoot>
      <div className="px-2">{children}</div>
    </TimelineRoot>
  );
}

export default ResponseInset;
