"use client";

import "@opal/components/presence/styles.css";
import React, {
  useEffect,
  useEffectEvent,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { cn, mergeRefs, prefersReducedMotion } from "@opal/utils";
import type { ExtremaSizeVariants, WithoutStyles } from "@opal/types";
import { heightVariants, widthVariants } from "@opal/shared";

/**
 * Where the content comes from or goes to. `below`: 8px down. `end` /
 * `start`: 8px toward the inline end / start, mirrored in right-to-left text.
 * `none`: a plain fade.
 */
type PresenceSide = "below" | "end" | "start" | "none";

/** shown ↔ leaving → (collapsing →) hidden → entering → shown */
type PresencePhase = "entering" | "shown" | "leaving" | "collapsing" | "hidden";

type PresenceProps = WithoutStyles<React.HTMLAttributes<HTMLDivElement>> & {
  children: React.ReactNode;
  /**
   * Whether the content is present. `true` plays the entry; a change to
   * `false` plays the exit, then renders nothing. @default true
   */
  show?: boolean;
  /** Where the content enters from. @default "below" */
  from?: PresenceSide;
  /** Where the content leaves to. @default the same side as `from` */
  to?: PresenceSide;
  /**
   * Play the entry when the content is present on mount. `false` shows it at
   * once; later changes of `show` still animate. @default true
   */
  appear?: boolean;
  /**
   * Open the height from zero before the entry, and close it after the exit,
   * so the content around it moves aside smoothly. @default false
   */
  grow?: boolean;
  /**
   * Milliseconds to wait before the entry starts, so a group of contents
   * that appear together can arrive one after another. @default 0
   */
  delay?: number;
  /** Called once the exit has finished and the content is gone. */
  onExited?: () => void;
  /** Width preset. @default "full" */
  width?: ExtremaSizeVariants;
  /** Height preset. When omitted, no height class is applied. */
  height?: ExtremaSizeVariants;
  /** Ref forwarded to the root `<div>`. */
  ref?: React.Ref<HTMLDivElement>;
};

/**
 * Which way the content moves. `forward`: the old content leaves toward the
 * inline start and the new content arrives from the inline end. `back` is the
 * mirror. Both follow the text direction.
 */
type PresenceSwapDirection = "forward" | "back";

/**
 * Which size follows the content. `block`: the height, for stacked content.
 * `inline`: the width, for content in a row, like a button whose label
 * changes.
 */
type PresenceSwapAxis = "block" | "inline";

/** idle → exiting → resizing → idle */
type PresenceSwapPhase = "idle" | "exiting" | "resizing";

type PresenceSwapProps = WithoutStyles<React.HTMLAttributes<HTMLDivElement>> & {
  /** Identity of the content. A change plays the swap. */
  swapKey: React.Key;
  /** @default "forward" */
  direction?: PresenceSwapDirection;
  /** @default "block" */
  axis?: PresenceSwapAxis;
  /**
   * Between swaps, the box animates to each new size of its content. Turn it
   * off for content that animates its own size (a card that unfolds): the
   * box then takes the content's size as it changes. Swaps still animate the
   * size. @default true
   */
  smoothResize?: boolean;
  children: React.ReactNode;
};

// A transition waits for `transitionend`; this is the fallback if it never
// fires.
const TRANSITION_FALLBACK_MS = 400;

/**
 * The content's size on `axis`. Its own CSS may cap its width at the box's,
 * which is the previous size, so the width is read uncapped: the box can
 * then grow to a longer title. It is rounded up, so no fraction is cut.
 */
function contentSize(content: HTMLElement, axis: PresenceSwapAxis): number {
  if (axis !== "inline") return content.offsetHeight;
  const { maxWidth } = content.style;
  content.style.maxWidth = "none";
  const width = content.getBoundingClientRect().width;
  content.style.maxWidth = maxWidth;
  return Math.ceil(width);
}

/**
 * Animates content in when it appears and out when it goes. Drive it with
 * `show`: the exit plays before the content is removed. Without `show`, it
 * plays the entry once, on mount. Change the `key` to play the entry again.
 * To replace content with an exit and an entry, use `Presence.Swap`.
 *
 * @example
 * ```tsx
 * <Presence key={pathname} height="full">
 *   {page}
 * </Presence>
 *
 * <Presence show={hasPrevious} from="end" width="fit">
 *   <BackButton />
 * </Presence>
 * ```
 */
function PresenceRoot({
  children,
  show = true,
  from = "below",
  to,
  appear = true,
  grow = false,
  delay = 0,
  onExited,
  width = "full",
  height,
  ref,
  ...props
}: PresenceProps) {
  const [phase, setPhase] = useState<PresencePhase>(
    show ? (appear ? "entering" : "shown") : "hidden"
  );
  const [shownFor, setShownFor] = useState(show);
  // With `appear={false}`, `grow` content present on mount also skips the
  // height opening, until it first leaves.
  const [skipOpen, setSkipOpen] = useState(!appear && show);
  // An exit skipped for reduced motion reports `onExited` after the commit.
  const [skippedExit, setSkippedExit] = useState(false);

  if (show !== shownFor) {
    setShownFor(show);
    if (!show) setSkipOpen(false);
    if (prefersReducedMotion()) {
      setPhase(show ? "shown" : "hidden");
      if (!show && phase !== "hidden") setSkippedExit(true);
    } else if (show) {
      setPhase("entering");
    } else if (phase !== "hidden") {
      setPhase("leaving");
    }
  }

  // Hide and report in the same update, so a parent can render what comes
  // next without a frame of empty space.
  function finishExit() {
    setPhase("hidden");
    onExited?.();
  }

  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- reports a skipped exit to onExited after commit, since render detects the skip and cannot call the parent
  useEffect(() => {
    if (!skippedExit) return;
    setSkippedExit(false);
    onExited?.();
  }, [skippedExit, onExited]);

  // The collapse never stalls when `transitionend` does not arrive.
  const finishPendingExit = useEffectEvent(finishExit);
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- finishes the collapse if the browser never sends transitionend
  useEffect(() => {
    if (phase !== "collapsing") return;
    const fallback = window.setTimeout(
      () => finishPendingExit(),
      TRANSITION_FALLBACK_MS
    );
    return () => window.clearTimeout(fallback);
  }, [phase]);

  function advance(event: React.AnimationEvent<HTMLDivElement>) {
    // Only this layer's own animation, not one inside the content.
    if (event.target !== event.currentTarget) return;
    if (phase === "entering") setPhase("shown");
    else if (phase === "leaving") {
      if (grow) setPhase("collapsing");
      else finishExit();
    }
  }

  function skipAnimation(animationName: string) {
    if (phase === "entering" && animationName === "opal-presence-in") {
      setPhase("shown");
    } else if (phase === "leaving" && animationName === "opal-presence-out") {
      finishExit();
    }
  }

  // React has no prop for `animationcancel`, so it is a native listener.
  const onSkipAnimation = useEffectEvent(skipAnimation);
  const [motionElement, setMotionElement] = useState<HTMLDivElement | null>(
    null
  );
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- handles native animation cancellation on the element that animates
  useEffect(() => {
    if (!motionElement) return;
    const onCancel = (event: AnimationEvent) => {
      if (event.target === event.currentTarget) {
        onSkipAnimation(event.animationName);
      }
    };
    motionElement.addEventListener("animationcancel", onCancel);
    return () => motionElement.removeEventListener("animationcancel", onCancel);
  }, [motionElement]);
  const rootRef = useMemo(() => mergeRefs(ref, setMotionElement), [ref]);

  if (phase === "hidden") return null;

  const motionProps = {
    "data-presence-phase": phase,
    "data-presence-from": from,
    "data-presence-to": to ?? from,
    inert: phase === "leaving" || phase === "collapsing" || undefined,
    onAnimationEnd: advance,
  };
  const rootClassName = cn(
    "opal-presence",
    widthVariants[width],
    height && heightVariants[height]
  );
  const delayStyle:
    | (React.CSSProperties & Record<"--opal-presence-delay", string>)
    | undefined = delay ? { "--opal-presence-delay": `${delay}ms` } : undefined;

  if (!grow) {
    return (
      <div
        {...props}
        {...motionProps}
        ref={rootRef}
        className={cn(rootClassName, "opal-presence-motion")}
        style={delayStyle}
      >
        {children}
      </div>
    );
  }

  // The root opens and closes the height; the inner element fades.
  return (
    <div
      {...props}
      ref={ref}
      className={rootClassName}
      style={delayStyle}
      data-presence-grow=""
      data-presence-phase={phase}
      data-presence-skip-open={skipOpen || undefined}
      onTransitionEnd={(event) => {
        if (
          phase === "collapsing" &&
          event.target === event.currentTarget &&
          event.propertyName === "grid-template-rows"
        ) {
          finishExit();
        }
      }}
    >
      <div
        {...motionProps}
        ref={setMotionElement}
        className="opal-presence-motion"
      >
        {children}
      </div>
    </div>
  );
}

/**
 * Replaces one piece of content with another, like a carousel step: the old
 * content leaves through a `Presence` exit, the box resizes to the new
 * content, then the new content plays a `Presence` entry from the other side.
 * Content changes that keep the same `swapKey` resize smoothly too.
 *
 * @example
 * ```tsx
 * <Presence.Swap swapKey={step} direction={isForward ? "forward" : "back"}>
 *   <StepCard step={step} />
 * </Presence.Swap>
 * ```
 */
function PresenceSwap({
  swapKey,
  direction = "forward",
  axis = "block",
  smoothResize = true,
  children,
  ...props
}: PresenceSwapProps) {
  const [shownKey, setShownKey] = useState(swapKey);
  const [phase, setPhase] = useState<PresenceSwapPhase>("idle");
  const [motionDirection, setMotionDirection] =
    useState<PresenceSwapDirection>(direction);
  // Each swap mounts a new `Presence`; the first one shows without an entry.
  const [generation, setGeneration] = useState(0);
  const [outgoing, setOutgoing] = useState<React.ReactNode>(null);
  const [size, setSize] = useState<number | null>(null);

  const contentRef = useRef<HTMLDivElement>(null);
  const [shownChildren, setShownChildren] = useState<React.ReactNode>(children);

  if (swapKey !== shownKey) {
    setShownKey(swapKey);
    setMotionDirection(direction);
    if (prefersReducedMotion()) {
      setPhase("idle");
    } else if (phase === "idle") {
      setOutgoing(shownChildren);
      setPhase("exiting");
    }
  }

  // Keep the leaving snapshot current whenever `children` is on screen (every
  // phase but the exit, which shows `outgoing`).
  if (phase !== "exiting" && !Object.is(children, shownChildren)) {
    setShownChildren(children);
  }

  const phaseRef = useRef(phase);
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- lets the mutation observer check whether a swap is in progress
  useLayoutEffect(() => {
    phaseRef.current = phase;
  }, [phase]);

  // Track the content's size on `axis`, so the box animates to every new size.
  // Also measure on each new key: capped at the old box, the content's own
  // box may not change, so the resize observer would not report a longer
  // title. New text under the same key is capped the same way, so a mutation
  // observer measures it when the DOM changes.
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- resize and mutation observers that track the content size so the box animates to it
  useLayoutEffect(() => {
    const content = contentRef.current;
    if (!content) return;
    const measure = () => setSize(contentSize(content, axis));
    measure();
    const resizeObserver = new ResizeObserver(measure);
    resizeObserver.observe(content);
    const mutationObserver = new MutationObserver(() => {
      if (phaseRef.current === "idle") measure();
    });
    mutationObserver.observe(content, {
      characterData: true,
      childList: true,
      subtree: true,
    });
    return () => {
      resizeObserver.disconnect();
      mutationObserver.disconnect();
    };
  }, [axis, shownKey]);

  // Resizing: go straight on when the new content is the same size as the old,
  // and never stall if `transitionend` does not arrive. Runs once per phase
  // change, against the size the box had when the resize began.
  const sizeRef = useRef(size);
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- records the committed size for the next DOM measurement during resize
  useLayoutEffect(() => {
    sizeRef.current = size;
  }, [size]);
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- measures the content and starts a fallback timer so the resize never stalls without transitionend
  useLayoutEffect(() => {
    if (phase !== "resizing") return;
    const content = contentRef.current;
    const next = content ? contentSize(content, axis) : null;
    if (next === null || next === sizeRef.current) {
      setPhase("idle");
      return;
    }
    // The content's own box can stay capped at the old width, so the
    // observer may never report the new size; set it here.
    setSize(next);
    const fallback = window.setTimeout(
      () => setPhase("idle"),
      TRANSITION_FALLBACK_MS
    );
    return () => window.clearTimeout(fallback);
  }, [phase, axis]);

  const sizeProperty = axis === "inline" ? "width" : "height";
  const forward = motionDirection === "forward";

  return (
    <div
      {...props}
      className="opal-presence-swap"
      data-swap-axis={axis}
      style={
        // Unset while idle without `smoothResize`: the box is the content's
        // size. The size is still measured, for the next swap to start from.
        size === null || (phase === "idle" && !smoothResize)
          ? undefined
          : axis === "inline"
            ? { width: size }
            : { height: size }
      }
      onTransitionEnd={(event) => {
        if (
          phase === "resizing" &&
          event.target === event.currentTarget &&
          event.propertyName === sizeProperty
        ) {
          setPhase("idle");
        }
      }}
    >
      <div
        ref={contentRef}
        className="opal-presence-swap-content"
        data-swap-phase={phase}
      >
        <PresenceRoot
          key={generation}
          show={phase !== "exiting"}
          appear={generation > 0}
          from={forward ? "end" : "start"}
          to={forward ? "start" : "end"}
          width={axis === "inline" ? "fit" : "full"}
          onExited={() => {
            setGeneration((current) => current + 1);
            setPhase("resizing");
          }}
        >
          {phase === "exiting" ? outgoing : children}
        </PresenceRoot>
      </div>
    </div>
  );
}

const Presence = Object.assign(PresenceRoot, { Swap: PresenceSwap });

export {
  Presence,
  type PresenceProps,
  type PresenceSide,
  type PresenceSwapProps,
  type PresenceSwapDirection,
  type PresenceSwapAxis,
};
