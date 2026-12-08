"use client";

import { useEffect, useRef, useState } from "react";
import type { KeyboardEvent, PointerEvent } from "react";
import useScreenSize from "@opal/hooks/useScreenSize";

export default function useHoverPopover(disabled = false) {
  const { isMobile } = useScreenSize();
  const [mode, setMode] = useState<"hover" | "explicit" | null>(null);
  const trigger = useRef<HTMLElement | null>(null);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);

  function cancelHover() {
    if (timer.current !== null) clearTimeout(timer.current);
    timer.current = null;
  }

  function changeOpen(next: boolean) {
    cancelHover();
    if (!disabled || !next) setMode(next ? "explicit" : null);
  }

  function hover(event: PointerEvent, next: boolean) {
    if (event.pointerType !== "mouse") return;
    cancelHover();
    if (!disabled || !next) {
      timer.current = setTimeout(
        () => {
          timer.current = null;
          setMode((current) => {
            if (current === "explicit") return current;
            return next ? "hover" : null;
          });
        },
        next ? 100 : 250
      );
    }
  }

  function closeAndFocus(event?: Event | KeyboardEvent) {
    event?.preventDefault();
    event?.stopPropagation();
    changeOpen(false);
    trigger.current?.focus();
  }

  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- cancels the pending pointer timer when disabled changes or the popover unmounts
  useEffect(() => {
    if (disabled) changeOpen(false);
    return cancelHover;
  }, [disabled]);

  return {
    open: mode !== null,
    focusSearch: mode === "explicit",
    closeAndFocus,
    changeOpen,
    triggerProps: {
      ref: trigger,
      onPointerEnter: (event: PointerEvent) => hover(event, true),
      onPointerLeave: (event: PointerEvent) => hover(event, false),
      onFocus: cancelHover,
      onKeyDown: (event: KeyboardEvent) => {
        if (event.key !== "ArrowRight" || disabled) return;
        event.preventDefault();
        event.stopPropagation();
        changeOpen(true);
      },
    },
    contentProps: {
      side: isMobile ? ("top" as const) : ("right" as const),
      align: isMobile ? ("start" as const) : ("end" as const),
      alignOffset: isMobile ? 0 : -5,
      onPointerEnter: cancelHover,
      onPointerLeave: (event: PointerEvent) => hover(event, false),
      onOpenAutoFocus: (event: Event) => event.preventDefault(),
      onCloseAutoFocus: (event: Event) => event.preventDefault(),
      onEscapeKeyDown: closeAndFocus,
      onKeyDown: (event: KeyboardEvent) => {
        if (event.key !== "ArrowLeft") return;
        if (
          event.target instanceof HTMLInputElement &&
          event.target.selectionStart !== 0
        )
          return;
        closeAndFocus(event);
      },
    },
  };
}
