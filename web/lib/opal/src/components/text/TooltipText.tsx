"use client";

import { useCallback, useState } from "react";
import { Tooltip } from "@opal/components/tooltip/components";
import { TextElement, type TextProps } from "@opal/components/text/components";
import useOverflow from "@opal/hooks/useOverflow";
import { isRichNodes } from "@opal/utils";

/**
 * `Text` with its one tooltip: `tooltip` on every hover, or else, with
 * `overflowTooltip`, the full text while the clamp cuts it.
 */
function TooltipText({ tooltip, overflowTooltip, ref, ...props }: TextProps) {
  const [element, setElement] = useState<HTMLElement | null>(null);
  const overflowing = useOverflow(
    tooltip === undefined && overflowTooltip ? element : null
  );
  const setRef = useCallback(
    (node: HTMLElement | null) => {
      setElement(node);
      const cleanup = ref?.(node);
      return () => {
        setElement(null);
        if (typeof cleanup === "function") cleanup();
        else ref?.(null);
      };
    },
    [ref]
  );

  const content =
    tooltip ??
    (props.children === undefined || isRichNodes(props.children)
      ? undefined
      : props.children);

  return (
    <Tooltip
      tooltip={content}
      suppressed={tooltip === undefined && !overflowing}
      side="top"
      align={tooltip === undefined ? "start" : "center"}
    >
      <TextElement {...props} ref={setRef} />
    </Tooltip>
  );
}

export { TooltipText };
