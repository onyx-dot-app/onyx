import React from "react";
import { TimelineRoot } from "@/lib/timeline/components/primitives/TimelineRoot";

export interface ResponseInsetProps {
  /** A message's toolbar: punched in 0.25rem less, the inline padding of its
   *  buttons, so their icons line up with the text. */
  toolbar?: boolean;
  children?: React.ReactNode;
}

/**
 * An item of a response that is not a run card: answer text, the cursor, an
 * image or a card. A run card is a padded surface, so everything else punches
 * in to its content: the card's padding, its title's inset and its icon box's
 * padding, plus 1px because icon glyphs are drawn about 1px inside their box.
 * The item's start then lines up with the run card's visible icon.
 */
export function ResponseInset({
  toolbar = false,
  children,
}: ResponseInsetProps) {
  return (
    <TimelineRoot>
      <div
        className={
          toolbar
            ? "ps-[calc(var(--spacing-inline-4)+var(--timeline-header-text-padding-x)+var(--padding-text-2)+1px-0.25rem)]"
            : "ps-[calc(var(--spacing-inline-4)+var(--timeline-header-text-padding-x)+var(--padding-text-2)+1px)]"
        }
      >
        {children}
      </div>
    </TimelineRoot>
  );
}

export default ResponseInset;
