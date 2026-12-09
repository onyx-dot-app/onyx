"use client";

import { useEffect, useRef, useState } from "react";
import type { KeyboardEvent, PointerEvent } from "react";
import useScreenSize from "@/hooks/useScreenSize";

export default function useHoverPopover(disabled = false) {
  const { isMobile } = useScreenSize();
  const [open, setOpen] = useState(false);
  const trigger = useRef<HTMLElement | null>(null);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);

  function cancelHover() {
    if (timer.current !== null) clearTimeout(timer.current);
    timer.current = null;
  }

  function changeOpen(next: boolean) {
    cancelHover();
    if (!disabled || !next) setOpen(next);
  }

  function hover(event: PointerEvent, next: boolean) {
    if (event.pointerType !== "mouse") return;
    cancelHover();
    if (!disabled || !next) {
      timer.current = setTimeout(() => changeOpen(next), next ? 100 : 250);
    }
  }

  function closeAndFocus(event: Event | KeyboardEvent) {
    event.preventDefault();
    event.stopPropagation();
    changeOpen(false);
    trigger.current?.focus();
  }

  useEffect(() => {
    if (disabled) changeOpen(false);
    return cancelHover;
  }, [disabled]);

  return {
    open,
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
