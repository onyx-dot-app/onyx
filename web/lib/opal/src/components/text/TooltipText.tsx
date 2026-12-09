"use client";

import { useState } from "react";
import { flushSync } from "react-dom";
import { Tooltip } from "@opal/components/tooltip/components";
import { TextElement, type TextProps } from "@opal/components/text/components";
import { overflows } from "@opal/hooks/useOverflow";
import { isRichNodes } from "@opal/utils";

/**
 * `Text` with its one tooltip: `tooltip` on every hover, or else, with
 * `overflowTooltip`, the full text while the clamp cuts it.
 */
function TooltipText({
  tooltip,
  overflowTooltip,
  onPointerEnter,
  onFocus,
  ...props
}: TextProps) {
  const [overflowing, setOverflowing] = useState(false);
  const measures = tooltip === undefined && !!overflowTooltip;

  // Measured when the tooltip can open, not on mount: a list of clamped rows
  // would otherwise force a layout per row each time it renders. Applied at
  // once, as a suppressed tooltip ignores the pointer move that follows.
  const measure = (event: React.SyntheticEvent<HTMLElement>) => {
    if (!measures) return;
    const overflowing = overflows(event.currentTarget);
    flushSync(() => setOverflowing(overflowing));
  };

  const content =
    tooltip ??
    (props.children === undefined || isRichNodes(props.children)
      ? undefined
      : props.children);

  // Suppressed rather than dropped: dropping the tooltip changes the tree's
  // shape, which remounts the text.
  return (
    <Tooltip
      tooltip={content}
      suppressed={tooltip === undefined && !overflowing}
      side="top"
      align={tooltip === undefined ? "start" : "center"}
    >
      <TextElement
        {...props}
        onPointerEnter={(event) => {
          measure(event);
          onPointerEnter?.(event);
        }}
        onFocus={(event) => {
          measure(event);
          onFocus?.(event);
        }}
      />
    </Tooltip>
  );
}

export { TooltipText };
