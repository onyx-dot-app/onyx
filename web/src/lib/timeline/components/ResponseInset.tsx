import React from "react";
import { MESSAGE_INSET } from "@/lib/chat/layout";
import { TimelineRoot } from "@/lib/timeline/components/primitives/TimelineRoot";

export interface ResponseInsetProps {
  children?: React.ReactNode;
}

/**
 * A punched-in item of a response: answer text, an image, a card. Each one
 * has the text inset of the content rail (`MESSAGE_INSET`); a run card, a
 * question card or a bordered notice sits at the response's edge instead.
 */
export function ResponseInset({ children }: ResponseInsetProps) {
  return (
    <TimelineRoot flush>
      <div className={MESSAGE_INSET.text}>{children}</div>
    </TimelineRoot>
  );
}

export default ResponseInset;
