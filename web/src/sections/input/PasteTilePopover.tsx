"use client";

import { useCallback, useRef, useState } from "react";
import { useEventListener, useFocusOnMount, useIsClient } from "@opal/hooks";
import { createPortal } from "react-dom";
import { useTranslations } from "next-intl";
import { Button } from "@opal/components";
import { SvgArrowRight } from "@opal/icons";

interface PasteTilePopoverProps {
  text: string;
  tileElement: HTMLElement;
  onDismiss: () => void;
  onTextChange: (newText: string) => void;
  onExpand: () => void;
}

// Popover anchored to a paste tile that lets the user view/edit the full
// pasted text. Rendered via portal so it floats above the contentEditable.
// Uses raw HTML elements because it sits outside the opal/refresh component
// tree (the tile itself is a raw DOM node inside contentEditable).
function PasteTilePopover({
  text,
  tileElement,
  onDismiss,
  onTextChange,
  onExpand,
}: PasteTilePopoverProps) {
  const t = useTranslations("chat.input");
  const focusTextarea = useFocusOnMount<HTMLTextAreaElement>();
  const [rect, setRect] = useState(() => tileElement.getBoundingClientRect());
  const rafId = useRef<number | null>(null);

  const updateRect = useCallback(() => {
    if (rafId.current !== null) return;
    rafId.current = requestAnimationFrame(() => {
      rafId.current = null;
      setRect(tileElement.getBoundingClientRect());
    });
  }, [tileElement]);

  const isClient = useIsClient();
  useEventListener(isClient && document, "keydown", (e) => {
    if (e.key === "Escape") {
      e.stopPropagation();
      onDismiss();
    }
  });
  useEventListener(isClient && window, "resize", updateRect);
  useEventListener(isClient && document, "scroll", updateRect, {
    capture: true,
  });

  // Browser-only: measures the viewport and portals into document.body.
  if (!isClient) return null;

  const POPOVER_MAX_H = 340;
  const POPOVER_MAX_W = 400;
  const GAP = 4;
  const fitsBelow = rect.bottom + GAP + POPOVER_MAX_H < window.innerHeight;
  const left = Math.min(rect.left, window.innerWidth - POPOVER_MAX_W - GAP);

  return createPortal(
    <>
      <div
        data-testid="paste-tile-backdrop"
        className="fixed inset-0 z-40"
        aria-hidden
        onClick={onDismiss}
      />
      <div
        role="dialog"
        aria-label={t("pasteTilePopover.dialog.ariaLabel")}
        className="fixed z-50 bg-background-neutral-00 border border-border-01 rounded-08 shadow-box-02 p-1 max-w-[400px]"
        style={{
          left: Math.max(GAP, left),
          ...(fitsBelow
            ? { top: rect.bottom + GAP }
            : { bottom: window.innerHeight - rect.top + GAP }),
        }}
      >
        <textarea
          ref={focusTextarea}
          defaultValue={text}
          onChange={(e) => onTextChange(e.target.value)}
          className="w-full resize-none rounded-04 border-none bg-transparent p-2 font-mono outline-hidden"
          style={{
            fontSize: "0.8125rem",
            color: "var(--text-04)",
            minHeight: "4rem",
            maxHeight: "16rem",
            fieldSizing: "content",
          }}
        />
        <div className="flex justify-end border-t border-border-01 px-1 pt-1">
          <Button
            variant="default"
            prominence="tertiary"
            size="xs"
            rightIcon={SvgArrowRight}
            onClick={onExpand}
            tooltip={t("pasteTilePopover.expandButton.tooltip")}
          >
            {t("pasteTilePopover.expandButton.label")}
          </Button>
        </div>
      </div>
    </>,
    document.body
  );
}

export type { PasteTilePopoverProps };
export default PasteTilePopover;
