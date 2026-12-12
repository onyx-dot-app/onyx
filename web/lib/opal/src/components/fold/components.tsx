"use client";

import "@opal/components/fold/styles.css";
import React, {
  createContext,
  useContext,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
} from "react";
import { prefersReducedMotion } from "@opal/utils";

/** How long a fold takes to open or close, in ms. */
const FOLD_OPEN_MS: number = 220;

/** Slow at both ends, even in the middle. */
function easeInOut(t: number): number {
  return t < 0.5 ? 4 * t * t * t : 1 - (-2 * t + 2) ** 3 / 2;
}

/** The scroll area that the folds inside `Fold.ScrollArea` live in. */
const FoldScrollAreaContext = createContext<
  React.RefObject<HTMLElement | null> | undefined
>(undefined);

interface FoldScrollAreaProps {
  /** The element that scrolls the folds inside. */
  scrollContainerRef: React.RefObject<HTMLElement | null>;
  children: React.ReactNode;
}

/**
 * Tells the folds inside which element scrolls them, so an opening fold
 * scrolls it in the same frame as its own growth. It adds no element.
 */
function FoldScrollArea({ scrollContainerRef, children }: FoldScrollAreaProps) {
  return (
    <FoldScrollAreaContext.Provider value={scrollContainerRef}>
      {children}
    </FoldScrollAreaContext.Provider>
  );
}

type FoldProps = {
  /** Whether the fold is open. */
  open: boolean;
  /**
   * Keep the children while closed, e.g. so form fields inside keep their
   * state. Off, a closed fold drops them once it finishes closing.
   */
  keepMounted?: boolean;
  /** The fold's id, for a control that points at it with `aria-controls`. */
  id?: string;
  /**
   * Wraps the fold in a frame, such as a bordered box. The frame's height
   * follows the animation, so its edges move with it, and it stays visible;
   * only the content inside fades. A fully closed fold's frame has no height,
   * and should show no edge then (see `data-visible` on the root).
   */
  frame?: (content: React.ReactNode) => React.ReactNode;
  children?: React.ReactNode;
};

/**
 * Content that opens and closes as an accordion item: its height animates in
 * JavaScript, one curve each way (`FOLD_OPEN_MS`, ease-in-out) with the fade
 * alongside. It paints nothing of its own, so the content stays part of
 * whatever surrounds it.
 *
 * Inside a `Fold.ScrollArea`, an opening fold also scrolls that area in the
 * same frame as its own growth, to show as much of its item (its parent
 * element) as fits. Elsewhere it only opens and closes.
 *
 * A closed fold takes no space. Its children stay through the closing
 * animation, so it has something to collapse, then drop, unless
 * `keepMounted`. While closed or closing it is inert and hidden from
 * assistive tech.
 */
function FoldRoot({
  open,
  keepMounted = false,
  id,
  frame,
  children,
}: FoldProps) {
  const scrollContainerRef = useContext(FoldScrollAreaContext);
  const boxRef = useRef<HTMLDivElement>(null);
  const contentRef = useRef<HTMLDivElement>(null);
  const rootRef = useRef<HTMLDivElement>(null);
  const frameRef = useRef<number | null>(null);
  // True while a close animates, the window where the children must stay
  // mounted though `open` is false.
  const [closing, setClosing] = useState<boolean>(false);
  const [previousOpen, setPreviousOpen] = useState<boolean>(open);
  if (open !== previousOpen) {
    setPreviousOpen(open);
    setClosing(!open);
  }
  const mounted: boolean = keepMounted || open || closing;

  useEffect(
    () => () => {
      if (frameRef.current !== null) cancelAnimationFrame(frameRef.current);
    },
    []
  );

  // The effect owns the box's height and the content's opacity. Open from the
  // start, the fold shows at once, with no animation.
  const firstRun = useRef(true);
  useLayoutEffect(() => {
    const box = boxRef.current;
    const content = contentRef.current;
    if (!box || !content) return;
    if (firstRun.current) {
      firstRun.current = false;
      box.style.height = open ? "" : "0px";
      content.style.opacity = open ? "" : "0";
      return;
    }
    if (frameRef.current !== null) cancelAnimationFrame(frameRef.current);
    frameRef.current = null;

    if (prefersReducedMotion()) {
      box.style.height = open ? "" : "0px";
      content.style.opacity = open ? "" : "0";
      if (!open) setClosing(false);
      return;
    }

    // A change mid-animation continues from the current height and opacity.
    const from = box.getBoundingClientRect().height;
    const to = open ? content.offsetHeight : 0;
    const startOpacity = parseFloat(getComputedStyle(content).opacity);
    const container = scrollContainerRef?.current ?? null;
    const item = rootRef.current?.parentElement ?? null;
    let height = from;
    const start = performance.now();
    box.style.height = `${from}px`;

    const step = (now: number) => {
      frameRef.current = null;
      const t = Math.min(1, (now - start) / FOLD_OPEN_MS);
      const eased = easeInOut(t);
      const next = from + (to - from) * eased;
      box.style.height = `${next}px`;
      content.style.opacity = String(
        startOpacity + ((open ? 1 : 0) - startOpacity) * eased
      );
      // Inside a scroll area, an opening fold shows as much of its item as
      // fits: the scroll grows with it, by what is newly hidden below, never
      // past the item's top.
      if (open && container && item) {
        const gained = next - height;
        const itemBox = item.getBoundingClientRect();
        const areaBox = container.getBoundingClientRect();
        const hidden = Math.min(
          itemBox.bottom - areaBox.bottom,
          itemBox.top - areaBox.top
        );
        if (gained > 0 && hidden > 0)
          container.scrollTop += Math.min(gained, hidden);
      }
      height = next;
      if (t < 1) {
        frameRef.current = requestAnimationFrame(step);
        return;
      }
      box.style.height = open ? "" : "0px";
      content.style.opacity = open ? "" : "0";
      if (!open) setClosing(false);
    };
    frameRef.current = requestAnimationFrame(step);
  }, [open, scrollContainerRef]);

  // The fade is on the content alone, so a frame around it stays visible.
  const box = (
    <div ref={boxRef} className="opal-fold-grid">
      <div ref={contentRef} className="opal-fold-content">
        {mounted ? children : null}
      </div>
    </div>
  );

  return (
    <div
      ref={rootRef}
      id={id}
      className="opal-fold"
      data-open={open ? "true" : "false"}
      // Fully closed: nothing inside, unless `keepMounted`.
      data-mounted={mounted ? "true" : "false"}
      // Open or closing: the fold has height. Unlike `data-mounted`, false
      // once closed even when `keepMounted` keeps the children.
      data-visible={open || closing ? "true" : "false"}
      aria-hidden={!open || undefined}
      inert={!open || undefined}
    >
      {frame ? frame(box) : box}
    </div>
  );
}

const Fold = Object.assign(FoldRoot, { ScrollArea: FoldScrollArea });

export { Fold, FOLD_OPEN_MS, type FoldProps, type FoldScrollAreaProps };
