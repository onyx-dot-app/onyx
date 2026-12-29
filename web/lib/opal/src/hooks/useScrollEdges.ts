"use client";

import { useCallback, useEffect, useState, type RefObject } from "react";

/** Whether content is hidden past each logical edge of a horizontal scroller. */
export interface ScrollEdges {
  start: boolean;
  end: boolean;
}

export interface UseScrollEdgesOptions {
  /**
   * The direction of the content. Give it when the scroller is `dir="ltr"`
   * around RTL content, so that `start` and `end` follow the content.
   * @default the scroller's own direction
   */
  direction?: "ltr" | "rtl";
}

export interface UseScrollEdgesReturn {
  edges: ScrollEdges;
  /** Measures again. Call it from the scroller's `onScroll`. */
  update: () => void;
  /** Scrolls the scroller only, the least distance, to show `element`. */
  reveal: (element: HTMLElement | null | undefined) => void;
}

function isRtl(element: HTMLElement): boolean {
  return getComputedStyle(element).direction === "rtl";
}

/**
 * Tracks which edges of a horizontal scroller hide content, for edge fades.
 * It measures on scroll (`update`), on a resize of the scroller or its first
 * child, and after `reveal`. A scroller with RTL content in an LTR box starts
 * at its right end.
 */
export default function useScrollEdges(
  ref: RefObject<HTMLElement | null>,
  { direction }: UseScrollEdgesOptions = {}
): UseScrollEdgesReturn {
  const [edges, setEdges] = useState<ScrollEdges>({
    start: false,
    end: false,
  });

  const update = useCallback(() => {
    const element = ref.current;
    if (!element) return;
    const native = isRtl(element);
    // An RTL scroller counts scrollLeft from 0 at its right end down.
    const fromLeft = native
      ? element.scrollWidth - element.clientWidth + element.scrollLeft
      : element.scrollLeft;
    const left = fromLeft > 1;
    const right = fromLeft + element.clientWidth < element.scrollWidth - 1;
    const rtl = (direction ?? (native ? "rtl" : "ltr")) === "rtl";
    const start = rtl ? right : left;
    const end = rtl ? left : right;
    setEdges((current) =>
      current.start === start && current.end === end ? current : { start, end }
    );
  }, [ref, direction]);

  useEffect(() => {
    const element = ref.current;
    if (!element) return;
    if (direction === "rtl" && !isRtl(element))
      element.scrollLeft = element.scrollWidth;
    update();
    if (typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(update);
    observer.observe(element);
    if (element.firstElementChild) observer.observe(element.firstElementChild);
    return () => observer.disconnect();
  }, [ref, direction, update]);

  const reveal = useCallback(
    (target: HTMLElement | null | undefined) => {
      const scroller = ref.current;
      if (!target || !scroller) return;
      const bounds = scroller.getBoundingClientRect();
      const targetBounds = target.getBoundingClientRect();
      if (targetBounds.left < bounds.left)
        scroller.scrollLeft += targetBounds.left - bounds.left;
      else if (targetBounds.right > bounds.right)
        scroller.scrollLeft += targetBounds.right - bounds.right;
      update();
    },
    [ref, update]
  );

  return { edges, update, reveal };
}

/**
 * Mask classes that fade a scroller's hidden edges, in logical direction:
 * put them on the scroller itself. Only for edges measured without the
 * `direction` option, because the `rtl:` variants follow the scroller's own
 * direction.
 */
export function scrollEdgeFadeClass(edges: ScrollEdges): string | undefined {
  if (edges.start && edges.end)
    return "[mask-image:linear-gradient(to_right,transparent,black_1.5rem,black_calc(100%-1.5rem),transparent)]";
  if (edges.start)
    return "[mask-image:linear-gradient(to_right,transparent,black_1.5rem)] rtl:[mask-image:linear-gradient(to_left,transparent,black_1.5rem)]";
  if (edges.end)
    return "[mask-image:linear-gradient(to_left,transparent,black_1.5rem)] rtl:[mask-image:linear-gradient(to_right,transparent,black_1.5rem)]";
  return undefined;
}
