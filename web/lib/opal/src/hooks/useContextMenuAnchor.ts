"use client";

import { useCallback, useMemo, useState } from "react";

/** A point in viewport coordinates, such as where a right-click landed. */
export interface AnchorPoint {
  x: number;
  y: number;
}

/** A zero-size anchor at `point`, for a `Dropdown`'s `virtualAnchor`. */
export function pointAnchor(point: AnchorPoint): {
  getBoundingClientRect: () => DOMRect;
} {
  return {
    getBoundingClientRect: () => new DOMRect(point.x, point.y, 0, 0),
  };
}

export interface UseContextMenuAnchorReturn {
  /** Where the menu opened, or null when it opened from its trigger. */
  point: AnchorPoint | null;
  /** Pass to the `Dropdown`'s `virtualAnchor`. */
  virtualAnchor: ReturnType<typeof pointAnchor> | undefined;
  /** Stops the browser's menu and anchors at the pointer. Open the menu after. */
  openAt: (event: {
    clientX: number;
    clientY: number;
    preventDefault: () => void;
  }) => void;
  /** Anchors at the trigger again. Call it when the menu closes. */
  clear: () => void;
}

/**
 * Opens a dropdown at a right-click:
 *
 *   const anchor = useContextMenuAnchor();
 *   <Dropdown open={open} virtualAnchor={anchor.virtualAnchor}
 *     onOpenChange={(next) => { setOpen(next); if (!next) anchor.clear(); }}>
 *   <Row onContextMenu={(event) => { anchor.openAt(event); setOpen(true); }} />
 */
export default function useContextMenuAnchor(): UseContextMenuAnchorReturn {
  const [point, setPoint] = useState<AnchorPoint | null>(null);
  const virtualAnchor = useMemo(
    () => (point ? pointAnchor(point) : undefined),
    [point]
  );
  const openAt = useCallback<UseContextMenuAnchorReturn["openAt"]>((event) => {
    event.preventDefault();
    setPoint({ x: event.clientX, y: event.clientY });
  }, []);
  const clear = useCallback(() => setPoint(null), []);
  return { point, virtualAnchor, openAt, clear };
}
