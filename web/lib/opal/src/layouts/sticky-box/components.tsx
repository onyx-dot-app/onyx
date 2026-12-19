"use client";

import "@opal/layouts/sticky-box/styles.css";
import {
  useCallback,
  useEffect,
  useImperativeHandle,
  useRef,
  useState,
} from "react";
import { cn, findScrollParent, smoothScroll } from "@opal/utils";
import { spacingToRem } from "@opal/shared";
import type { Spacing } from "@opal/types";

type StickyEdge = "top" | "bottom";

interface StickyBoxItemHandle {
  /**
   * Smoothly scrolls the container until the box's place in the flow sits
   * where it is pinned, so turning `active` off then shows no jump. Resolves
   * when the scroll ends, at once if the box is not pinned.
   */
  scrollToPlace: () => Promise<void>;
}

interface StickyBoxItemProps {
  /** The edge of the scroll container the box pins to. @default "top" */
  stick?: StickyEdge;
  /** Gap kept from that edge while pinned, as a spacing step. @default 0 */
  inset?: Spacing;
  /**
   * Whether the box sticks at all. Off, it is a plain block in the flow, so
   * a box can stick only while it has something to say.
   *
   * @default true
   */
  active?: boolean;
  /**
   * Cast a shadow while pinned. The shadow follows the shape of what is
   * inside, so a rounded card casts a rounded shadow.
   */
  shadow?: boolean;
  children: React.ReactNode;
  /** Ref forwarded to the root `<div>`. */
  ref?: React.Ref<HTMLDivElement>;
  /** Actions on the box, such as `scrollToPlace`. */
  handleRef?: React.Ref<StickyBoxItemHandle>;
}

/**
 * A block that pins to the top or bottom of its scroll container as the page
 * scrolls past it, on the `--z-sticky` level.
 *
 * CSS has no "is pinned" state, so `shadow` compares each scroll with the
 * box's place in the flow: once the scroll passes that place the box is
 * pinned, and `data-stuck` goes on the root.
 *
 * `position: sticky` needs the scroll container to be an ancestor with no
 * `overflow: hidden` between the two; the box cannot fix that for a caller.
 */
function StickyBoxItem({
  stick = "top",
  inset = 0,
  active = true,
  shadow = false,
  children,
  ref,
  handleRef,
}: StickyBoxItemProps) {
  const [stuck, setStuck] = useState(false);
  const rootRef = useRef<HTMLDivElement | null>(null);

  const setRoot = useCallback(
    (node: HTMLDivElement | null) => {
      rootRef.current = node;
      if (typeof ref === "function") ref(node);
      else if (ref) ref.current = node;
    },
    [ref]
  );

  useImperativeHandle(
    handleRef,
    () => ({
      scrollToPlace: async () => {
        const element = rootRef.current;
        if (!element || !active) return;
        // A pinned box reports its pinned position. Unstuck for one
        // synchronous measure, it reports its place in the flow; nothing
        // paints in between.
        const pinned = element.getBoundingClientRect();
        element.style.position = "static";
        const place = element.getBoundingClientRect();
        element.style.position = "";
        const delta =
          stick === "top"
            ? place.top - pinned.top
            : place.bottom - pinned.bottom;
        if (Math.abs(delta) < 1) return;
        await smoothScroll(findScrollParent(element), { by: delta });
      },
    }),
    [active, stick]
  );

  // Pinned means the scroll has passed the box's place in the flow. Where the
  // box is cannot say that: a box that rests on the pin line is in the same
  // place pinned or not. So its place is measured, and each scroll is
  // compared with it.
  useEffect(() => {
    const element = rootRef.current;
    if (!element || !active || !shadow) {
      setStuck(false);
      return;
    }
    const root = findScrollParent(element);
    const scroller = root ?? document.scrollingElement;
    if (!scroller) return;

    // The box's place in the flow, in the scroller's content coordinates.
    let placeTop = 0;
    let placeBottom = 0;
    const update = () => {
      const offset = parseFloat(getComputedStyle(element)[stick]) || 0;
      setStuck(
        stick === "top"
          ? scroller.scrollTop + offset > placeTop + 0.5
          : scroller.scrollTop + scroller.clientHeight - offset <
              placeBottom - 0.5
      );
    };
    const measure = () => {
      // Unstuck for one synchronous measure; nothing paints in between.
      element.style.position = "static";
      const place = element.getBoundingClientRect();
      element.style.position = "";
      const rootTop = root ? root.getBoundingClientRect().top : 0;
      placeTop = place.top - rootTop + scroller.scrollTop;
      placeBottom = place.bottom - rootTop + scroller.scrollTop;
      update();
    };
    measure();

    const scrollTarget: EventTarget = root ?? window;
    scrollTarget.addEventListener("scroll", update, { passive: true });
    // What is above the box, or the box, can change size and move its place.
    const resizeObserver = new ResizeObserver(measure);
    resizeObserver.observe(element);
    if (element.parentElement) resizeObserver.observe(element.parentElement);
    if (root) resizeObserver.observe(root);
    // With no scroll parent the viewport is the scroller, and no observed
    // element changes size with it.
    if (!root) window.addEventListener("resize", measure);
    return () => {
      scrollTarget.removeEventListener("scroll", update);
      if (!root) window.removeEventListener("resize", measure);
      resizeObserver.disconnect();
    };
  }, [active, shadow, stick, inset]);

  return (
    <div
      ref={setRoot}
      className={cn("opal-sticky-box", active && "opal-sticky-box-active")}
      data-stick={stick}
      data-stuck={stuck || undefined}
      style={
        active
          ? {
              [stick]: spacingToRem(inset),
            }
          : undefined
      }
    >
      {children}
    </div>
  );
}

interface StickyBoxRootProps {
  children: React.ReactNode;
  /** Ref forwarded to the root `<div>`. */
  ref?: React.Ref<HTMLDivElement>;
}

/**
 * The region its `StickyBox.Item`s pin inside.
 *
 * An item still sticks only within its own parent's box, so the parent must
 * span the region.
 */
function StickyBoxRoot({ children, ref }: StickyBoxRootProps) {
  return (
    <div ref={ref} className="opal-sticky-box-root">
      {children}
    </div>
  );
}

const StickyBox = { Root: StickyBoxRoot, Item: StickyBoxItem };

export {
  StickyBox,
  type StickyBoxItemHandle,
  type StickyBoxItemProps,
  type StickyBoxRootProps,
  type StickyEdge,
};
