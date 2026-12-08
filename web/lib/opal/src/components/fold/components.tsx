"use client";

import "@opal/components/fold/styles.css";
import React, {
  createContext,
  useContext,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { prefersReducedMotion } from "@opal/utils";
import { spacingToRem } from "@opal/shared";
import type { Spacing } from "@opal/types";

/** How long a fold takes to open or close, in ms. */
const FOLD_OPEN_MS: number = 200;

/** The fade's length, in ms. Opening, it starts once the height has finished;
 *  closing, it starts with the height. */
const FOLD_FADE_MS: number = 180;

/** Slow at both ends, even in the middle (a cubic ease-in-out). */
const FOLD_EASING = "cubic-bezier(0.65, 0, 0.35, 1)";

/** `FOLD_EASING` as a function of the animation's progress, for the scroll
 *  that moves with a fold. */
function easeInOutCubic(t: number): number {
  return t < 0.5 ? 4 * t * t * t : 1 - (-2 * t + 2) ** 3 / 2;
}

/**
 * Where a scroll area's scroll ends for an opening fold: the part of the
 * item hidden below once the fold has grown by `growth`, never past the
 * item's top.
 */
function openEndTop(
  container: HTMLElement,
  item: HTMLElement,
  growth: number
): number {
  const itemBox = item.getBoundingClientRect();
  const areaBox = container.getBoundingClientRect();
  return (
    container.scrollTop +
    Math.max(
      0,
      Math.min(
        itemBox.bottom + growth - areaBox.bottom,
        itemBox.top - areaBox.top
      )
    )
  );
}

/**
 * Where a scroll area's scroll ends for a closing fold: `startTop`, capped at
 * the area's maximum once the fold's `height` is gone.
 */
function closeEndTop(
  container: HTMLElement,
  startTop: number,
  height: number
): number {
  const contentHeight = container.scrollHeight - height;
  const areaHeight = Math.min(container.clientHeight, contentHeight);
  return Math.min(startTop, Math.max(0, contentHeight - areaHeight));
}

/** Scrolls the area at once to `openEndTop` of a fold that is open. */
function scrollToOpenEnd(container: HTMLElement, item: HTMLElement): void {
  container.scrollTop = openEndTop(container, item, 0);
}

/** The scroll area that the folds inside `Fold.ScrollArea` live in. */
interface FoldScrollArea {
  containerRef: React.RefObject<HTMLElement | null>;
  /** Makes a fold the one that scrolls the area: calls the last one's
   *  `stop`, unless it is the same. */
  claimScroll: (stop: () => void) => void;
}

const FoldScrollAreaContext = createContext<FoldScrollArea | undefined>(
  undefined
);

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
  const stopScrollRef = useRef<(() => void) | null>(null);
  const area = useMemo<FoldScrollArea>(
    () => ({
      containerRef: scrollContainerRef,
      claimScroll: (stop) => {
        if (stopScrollRef.current !== stop) stopScrollRef.current?.();
        stopScrollRef.current = stop;
      },
    }),
    [scrollContainerRef]
  );
  return (
    <FoldScrollAreaContext.Provider value={area}>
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
   * The height that a closed fold keeps, as a spacing step (`N / 4` rem), for
   * long content that shows its start. Content shorter than it shows whole.
   * Such a fold keeps its children, does not fade, and stays reachable while
   * closed.
   */
  peek?: Spacing;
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
 * the Web Animations API, one curve each way (`FOLD_OPEN_MS`, ease-in-out)
 * with the fade alongside. It paints nothing of its own, so the content stays part of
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
  peek,
  frame,
  children,
}: FoldProps) {
  const scrollArea = useContext(FoldScrollAreaContext);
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
  const peeks = peek !== undefined;
  const mounted: boolean = keepMounted || open || closing || peeks;

  // The running height and fade animations, and the pin's frame.
  const animationsRef = useRef<Animation[]>([]);
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- cancels the running Web Animations and the scroll frame on unmount
  useEffect(
    () => () => {
      animationsRef.current.forEach((animation) => animation.cancel());
      if (frameRef.current !== null) cancelAnimationFrame(frameRef.current);
    },
    []
  );

  // The effect owns the box's height and the content's opacity. Open from the
  // start, the fold shows at once, with no animation. The animations run in
  // the Web Animations API, so devtools (and a test through CDP) can pause or
  // slow them.
  const firstRun = useRef(true);
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- runs the height and fade Web Animations on the DOM and scrolls the scroll area with them
  useLayoutEffect(() => {
    const box = boxRef.current;
    const content = contentRef.current;
    if (!box || !content) return;
    // A fold that peeks is capped, not closed: its box keeps the height of
    // its content up to the cap, and its content never fades.
    const rest = () => {
      if (peek === undefined) {
        box.style.height = open ? "" : "0px";
        content.style.opacity = open ? "" : "0";
        return;
      }
      box.style.maxHeight = open ? "" : spacingToRem(peek);
    };
    const property = peek === undefined ? "height" : "maxHeight";
    if (firstRun.current) {
      firstRun.current = false;
      rest();
      return;
    }
    // A change mid-animation continues from the current (animated) height
    // and opacity, read before the running animations stop.
    const from = box.getBoundingClientRect().height;
    const startOpacity = parseFloat(getComputedStyle(content).opacity);
    animationsRef.current.forEach((animation) => animation.cancel());
    animationsRef.current = [];
    if (frameRef.current !== null) cancelAnimationFrame(frameRef.current);
    frameRef.current = null;

    // The resting styles; the animations play over them.
    rest();
    const container = scrollArea?.containerRef.current ?? null;
    const item = rootRef.current?.parentElement ?? null;
    // Without the Web Animations API (jsdom, old browsers), the fold
    // changes at once, as with reduced motion.
    if (prefersReducedMotion() || typeof box.animate !== "function") {
      if (!open) setClosing(false);
      // The fold has its full height now: show its item at once.
      else if (container && item) scrollToOpenEnd(container, item);
      return;
    }
    let to = 0;
    if (open) to = content.offsetHeight;
    else if (peek !== undefined) to = box.getBoundingClientRect().height;
    const timing = { duration: FOLD_OPEN_MS, easing: FOLD_EASING };
    let height = box.animate(
      // An accordion moves layout: the content below and the scroll area
      // follow the fold's height.
      [{ [property]: `${from}px` }, { [property]: `${to}px` }],
      timing
    );
    // Opening: the content fades in once the height has finished, so the
    // body opens empty, then shows. Closing: it fades out as the height
    // starts to drop. The fade holds its start while it waits (`fill`).
    const fade =
      peek === undefined
        ? content.animate(
            [{ opacity: startOpacity }, { opacity: open ? 1 : 0 }],
            {
              duration: FOLD_FADE_MS,
              delay: open ? FOLD_OPEN_MS : 0,
              easing: open ? "ease-out" : "ease-in",
              fill: "backwards",
            }
          )
        : null;
    animationsRef.current = fade ? [height, fade] : [height];
    // The fold's clock before the running height animation started: content
    // that grows while the fold opens replaces it (below).
    let offset = 0;
    let resize: ResizeObserver | null = null;
    const onHeightFinish = () => {
      // The opening fade can still run; a toggle or unmount must cancel it.
      animationsRef.current = fade ? [fade] : [];
      resize?.disconnect();
      if (!open) setClosing(false);
    };
    height.onfinish = onHeightFinish;

    // Inside a scroll area, the area's scroll moves with the fold, on the
    // fold's own curve and clock (the height animation's progress), so both
    // start slow, peak and settle together. Its end is set up front (content
    // that grows while the fold opens moves it, below):
    // - opening (pin): the part of the item hidden below once the fold reaches
    //   its full height, never past the item's top;
    // - closing (unpin): where the area ends up once the body is gone, the
    //   current scroll capped at the area's new maximum.
    // A scroll by the user against that direction stops it.
    const startTop = container?.scrollTop ?? 0;
    let endTop = startTop;
    let expectedTop = startTop;
    let userScrolled = false;
    const follow = () => {
      frameRef.current = null;
      if (!container) return;
      // A scroll against the motion, from where it left the area, is the
      // user's.
      const moved = container.scrollTop - expectedTop;
      if (open ? moved < -1 : moved > 1) {
        userScrolled = true;
        return;
      }
      const progress = Math.min(
        1,
        (offset + Number(height.currentTime ?? FOLD_OPEN_MS)) / FOLD_OPEN_MS
      );
      // Content added while the fold closes can let the scroll stay.
      if (!open)
        endTop = closeEndTop(
          container,
          startTop,
          box.getBoundingClientRect().height
        );
      container.scrollTop =
        startTop + (endTop - startTop) * easeInOutCubic(progress);
      expectedTop = container.scrollTop;
      if (progress < 1 && height.playState !== "idle")
        frameRef.current = requestAnimationFrame(follow);
    };
    // One fold at a time scrolls the area: a new one stops the last one's
    // scroll, but not its height.
    const stopScroll = () => {
      if (frameRef.current !== null) cancelAnimationFrame(frameRef.current);
      frameRef.current = null;
      userScrolled = true;
    };
    const startFollow = () => {
      if (
        frameRef.current !== null ||
        userScrolled ||
        Math.abs(endTop - startTop) <= 0.5
      )
        return;
      scrollArea?.claimScroll(stopScroll);
      frameRef.current = requestAnimationFrame(follow);
    };

    if (container && item) {
      if (open) {
        endTop = openEndTop(container, item, to - from);
      } else {
        endTop = closeEndTop(container, startTop, from);
      }
      startFollow();
    }
    if (!open) return;

    // Content that grows while the fold opens (a streaming body) moves both
    // ends: the height animates from its current value to the new height
    // over the time left, and the scroll shows the new part, also when the
    // item first fitted.
    const observer = new ResizeObserver(() => {
      const next = content.offsetHeight;
      if (Math.abs(next - to) <= 0.5 || height.playState === "finished") return;
      const elapsed = offset + Number(height.currentTime ?? 0);
      if (elapsed >= FOLD_OPEN_MS) return;
      to = next;
      const current = box.getBoundingClientRect().height;
      height.onfinish = null;
      height.cancel();
      offset = elapsed;
      height = box.animate(
        // An accordion moves layout, as above.
        [{ [property]: `${current}px` }, { [property]: `${to}px` }],
        { ...timing, duration: FOLD_OPEN_MS - elapsed }
      );
      height.onfinish = onHeightFinish;
      animationsRef.current = fade ? [height, fade] : [height];
      if (!container || !item) return;
      endTop = openEndTop(container, item, to - current);
      startFollow();
    });
    observer.observe(content);
    resize = observer;
    return () => observer.disconnect();
  }, [open, scrollArea, peek]);

  // The fade is on the content alone, so a frame around it stays visible.
  const box = (
    <div className="opal-fold-grid">
      <div ref={boxRef} className="opal-fold-inner">
        <div ref={contentRef} className="opal-fold-content">
          {mounted ? children : null}
        </div>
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
      data-visible={open || closing || peeks ? "true" : "false"}
      aria-hidden={(!open && !peeks) || undefined}
      inert={(!open && !peeks) || undefined}
    >
      {frame ? frame(box) : box}
    </div>
  );
}

const Fold = Object.assign(FoldRoot, { ScrollArea: FoldScrollArea });

export { Fold, FOLD_OPEN_MS, type FoldProps, type FoldScrollAreaProps };
