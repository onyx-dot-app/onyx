"use client";

import React, {
  createContext,
  useContext,
  useEffect,
  useRef,
  useState,
} from "react";
import { Presence } from "@opal/components";
import { Section } from "@opal/layouts";
import { cn, prefersReducedMotion } from "@opal/utils";
import { ResponseInset } from "@/lib/timeline/components/ResponseInset";
import {
  RESPONSE_CURSOR_ANCHOR_ATTRIBUTE,
  STREAMING_CURSOR_LOOK,
} from "@/lib/rehypeStreamingCursor";

/** The key of the cursor item (`responseCursorItem`). */
export const RESPONSE_CURSOR_KEY = "cursor";

const InCursorScopeContext = createContext(false);

/**
 * True inside a `Response` (or the `ResponseCursorScope` of its turn). A
 * streaming cursor there is a marker for the turn's one cursor, not a cursor
 * of its own.
 */
export function useInResponse(): boolean {
  return useContext(InCursorScopeContext);
}

/** How long the cursor glides when it moves to another block. */
const CURSOR_GLIDE_MS = 250;

/**
 * One item of a response, in arrival order. A `run` is a run card, `text` is
 * answer text (or anything that lines up with it, such as the cursor), and a
 * `card` is a block such as an image, a notice or an approval card. Every
 * kind but `run` punches in to the run card's content (`ResponseInset`).
 */
export interface ResponseItem {
  kind: "run" | "text" | "card";
  key: React.Key;
  node: React.ReactNode;
  /**
   * A `card` that is a step row of its own: no inset, and the step list's
   * 0.5rem gap above it instead of 0.75rem.
   */
  flush?: boolean;
  /**
   * Play the entry even when the item is present on the first render. Unset,
   * only items that arrive later play it.
   */
  appear?: boolean;
}

export interface ResponseProps {
  items: ResponseItem[];
  /** The response still works; see `ResponseCursorScope`. */
  working?: boolean;
}

interface Point {
  x: number;
  y: number;
}

/**
 * Keeps the turn's one cursor on its last marker (see
 * `RESPONSE_CURSOR_ANCHOR_ATTRIBUTE`). The cursor is a single element, so it
 * never restarts its pulse. Text pushes it along at once. A shown cursor that
 * moves between a waiting slot and text glides; a cursor that appears (first,
 * or after it was hidden) appears at its marker. A shown cursor whose marker
 * goes away rests at the marker's last place while the turn works, and fades
 * out there once the turn has finished. A hidden cursor fades out where it is
 * and does not move; with no marker, it stays hidden, as the content may have
 * moved under its old place.
 */
function useTurnCursor(
  rootRef: React.RefObject<HTMLDivElement | null>,
  cursorRef: React.RefObject<HTMLSpanElement | null>
): void {
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- MutationObserver and animation frame loop that move the cursor DOM node to the last marker
  useEffect(() => {
    const root = rootRef.current;
    const cursor = cursorRef.current;
    if (!root || !cursor) return;

    let frame: number | null = null;
    let shown = false;
    // Where the cursor rests: its last marker's place, and the marker's kind.
    let target: Point | null = null;
    let targetKind: string | null = null;
    // Where the cursor is drawn.
    let drawn: Point = { x: 0, y: 0 };
    // A glide eases from where it started to the target, so it lands smoothly
    // also on a marker that moves, such as one under a run card that opens.
    let glide: { from: Point; start: number } | null = null;

    const draw = (to: Point, now: number) => {
      drawn = to;
      if (glide) {
        const progress = (now - glide.start) / CURSOR_GLIDE_MS;
        if (progress >= 1) {
          glide = null;
        } else {
          // Ease out (cubic).
          const eased = 1 - (1 - progress) ** 3;
          drawn = {
            x: glide.from.x + (to.x - glide.from.x) * eased,
            y: glide.from.y + (to.y - glide.from.y) * eased,
          };
        }
      }
      cursor.style.transform = `translate(${drawn.x}px, ${drawn.y}px)`;
    };
    const hide = () => {
      cursor.style.opacity = "0";
      shown = false;
      glide = null;
    };

    const place = () => {
      frame = null;
      const anchors = root.querySelectorAll(
        `[${RESPONSE_CURSOR_ANCHOR_ATTRIBUTE}]`
      );
      const anchor = anchors.item(anchors.length - 1);
      const kind = anchor?.getAttribute(RESPONSE_CURSOR_ANCHOR_ATTRIBUTE);
      // The root's `data-cursor-hidden`, or a last marker of kind "hidden"
      // (text that streams into an open code block), says it may not show.
      if (root.hasAttribute("data-cursor-hidden") || kind === "hidden") {
        hide();
        return;
      }
      const now = performance.now();
      if (!anchor) {
        // The root's `data-working` says the turn still works: a shown
        // cursor rests at the last marker's place, ending a glide toward it,
        // until the next marker arrives or the turn ends.
        if (!target || !shown || !root.hasAttribute("data-working")) {
          hide();
          return;
        }
        draw(target, now);
        cursor.style.opacity = "1";
        shown = true;
        if (glide) frame = requestAnimationFrame(place);
        return;
      }
      const reduced = prefersReducedMotion();
      if (reduced || !shown) {
        // Reduced motion (also turned on mid-glide), or a cursor that
        // appears: it goes straight to its marker.
        glide = null;
      } else if (kind !== targetKind) {
        glide = { from: drawn, start: now };
      }
      const rootRect = root.getBoundingClientRect();
      const anchorRect = anchor.getBoundingClientRect();
      // Physical offsets: the cursor sits at `left-0`, in any direction.
      target = {
        x: anchorRect.left - rootRect.left,
        y: anchorRect.top - rootRect.top,
      };
      targetKind = kind ?? null;
      cursor.style.transition = reduced ? "none" : "opacity 250ms";
      draw(target, now);
      cursor.style.opacity = "1";
      shown = true;
      frame = requestAnimationFrame(place);
    };
    // The frames run while a marker or a glide may move the cursor. A
    // change to the content, or to whether the turn works or hides its
    // cursor, places it at once, before the browser paints it, so the cursor
    // never trails the text by a frame.
    const placeNow = () => {
      if (frame !== null) cancelAnimationFrame(frame);
      place();
    };

    place();
    const observer = new MutationObserver(placeNow);
    observer.observe(root, {
      childList: true,
      characterData: true,
      subtree: true,
      attributeFilter: ["data-working", "data-cursor-hidden"],
    });
    return () => {
      observer.disconnect();
      if (frame !== null) cancelAnimationFrame(frame);
    };
  }, [rootRef, cursorRef]);
}

interface ResponseCursorScopeProps {
  /**
   * The turn still works. The cursor stays visible until it has finished,
   * also while no block holds it.
   */
  working?: boolean;
  /** Hide the cursor, e.g. while the turn waits for the user to approve a
   *  tool call or answer a question. It wins over `working`. */
  hidden?: boolean;
  children: React.ReactNode;
}

/**
 * Draws one cursor for everything inside it: a whole turn, which in chat can
 * span several responses. A `Response` opens its own scope unless one is
 * already open around it.
 */
export function ResponseCursorScope({
  working = false,
  hidden = false,
  children,
}: ResponseCursorScopeProps) {
  const inScope = useContext(InCursorScopeContext);
  const rootRef = useRef<HTMLDivElement>(null);
  const cursorRef = useRef<HTMLSpanElement>(null);
  useTurnCursor(rootRef, cursorRef);

  if (inScope) return <>{children}</>;
  return (
    <InCursorScopeContext.Provider value>
      <div
        ref={rootRef}
        className="relative"
        data-working={working || undefined}
        data-cursor-hidden={hidden || undefined}
      >
        {children}
        {/* The outer element places and fades the cursor; the inner one
            pulses. A pulse animates opacity, which would override the fade. */}
        <span
          ref={cursorRef}
          data-testid="response-cursor"
          aria-hidden
          className="absolute top-0 left-0 pointer-events-none opacity-0"
        >
          <span className={cn(STREAMING_CURSOR_LOOK, "block")} />
        </span>
      </div>
    </InCursorScopeContext.Provider>
  );
}

/**
 * A response's layout: its items in arrival order,
 * 0.75rem apart, every item but a run card punched in (`ResponseInset`).
 *
 * The spacing is the column's gap, so an item that renders nothing (a hidden
 * run) takes no space. An item that arrives after the response first renders
 * opens its space: its height and the gap above it grow, then it fades in, so
 * whatever sits below slides down instead of snapping. Run cards do this themselves (`RunCard`).
 * Items present on the first render, such as saved history, appear at once.
 * Text that takes the cursor item's place appears at once too: the cursor
 * moves into it.
 */
export function Response({ items, working = false }: ResponseProps) {
  const [initialKeys] = useState(() => new Set(items.map((item) => item.key)));
  // The keys of the previous render, and the text that took the cursor
  // item's place in the last change. They update together: a state update
  // during render renders again before children mount, so the decision must
  // survive into the render that mounts the new text.
  const [keyState, setKeyState] = useState<{
    keys: React.Key[];
    replacingCursor: ReadonlySet<React.Key>;
  }>(() => ({
    keys: items.map((item) => item.key),
    replacingCursor: new Set(),
  }));
  const keys = items.map((item) => item.key);
  if (
    keys.length !== keyState.keys.length ||
    keys.some((key, index) => key !== keyState.keys[index])
  ) {
    const cursorReplaced =
      keyState.keys.includes(RESPONSE_CURSOR_KEY) &&
      !keys.includes(RESPONSE_CURSOR_KEY);
    setKeyState({
      keys,
      replacingCursor: new Set(
        cursorReplaced
          ? items
              .filter(
                (item) =>
                  item.kind === "text" && !keyState.keys.includes(item.key)
              )
              .map((item) => item.key)
          : []
      ),
    });
  }

  return (
    <ResponseCursorScope working={working}>
      <Section alignItems="stretch" gap={3} height="auto">
        {items.map((item, index) => {
          if (item.kind === "run") {
            return <React.Fragment key={item.key}>{item.node}</React.Fragment>;
          }
          const appear =
            item.appear ??
            (!initialKeys.has(item.key) &&
              !keyState.replacingCursor.has(item.key));
          return (
            // An arriving item opens the column's gap above it with its
            // height, so what sits below it (the cursor too) slides down
            // instead of jumping by the gap first.
            <div
              key={item.key}
              className={cn(
                item.flush && index > 0 && "-mt-1",
                appear &&
                  index > 0 &&
                  "transition-[margin-top] duration-200 ease-out motion-reduce:transition-none",
                appear &&
                  index > 0 &&
                  (item.flush ? "starting:-mt-4" : "starting:-mt-3")
              )}
            >
              <Presence appear={appear} grow>
                {/* Every item but a run card punches in to the run card's
                    content. */}
                <ResponseInset flush={item.flush}>{item.node}</ResponseInset>
              </Presence>
            </div>
          );
        })}
      </Section>
    </ResponseCursorScope>
  );
}

export default Response;
