"use client";

import { prefersReducedMotion } from "@opal/utils";
import React, { useState, useEffect, useCallback, useRef } from "react";

export interface TabsContextValue {
  variant: "contained" | "pill" | "underline";
  /** The panel takes the height left under the list. */
  fill?: boolean;
  /** The selected tab's value, so a trigger knows whether it is selected. */
  activeValue: string | undefined;
}

export const TabsContext = React.createContext<TabsContextValue | undefined>(
  undefined
);

export function useTabsContext(): TabsContextValue | undefined {
  return React.useContext(TabsContext);
}

/** The active tab's box, relative to the element the indicators live in. */
export interface IndicatorStyle {
  left: number;
  top: number;
  width: number;
  height: number;
  opacity: number;
}

/**
 * Tracks the active tab's box so the sliding indicators (every variant's
 * active surface, and the pill/underline bar) can move to it. Uses
 * MutationObserver to react to Radix's data-state changes and ResizeObserver
 * to react to tab size changes.
 *
 * The box is measured in `originRef`'s content coordinates: the element the
 * indicators are absolutely positioned in. When that element scrolls, the
 * indicators scroll (and overscroll) with the tabs, so scrolling never
 * changes the box.
 *
 * `animate` is true only when the box moved because the selection changed
 * from one placed tab to another. A box that moves for any other reason
 * snaps: the first placement, a resize, or an ancestor that animates or
 * settles its layout. A hidden list, such as one in an inactive panel,
 * measures as an empty box and forgets its placement, so the next real
 * position also snaps.
 */
export function useTabIndicator(
  listRef: React.RefObject<HTMLElement | null>,
  originRef: React.RefObject<HTMLElement | null>,
  activeValue?: string,
  /** The items whose size the indicator follows. `InputChoice` passes its own. */
  itemSelector: string = '[role="tab"]'
): { style: IndicatorStyle; animate: boolean } {
  const [style, setStyle] = useState<IndicatorStyle>({
    left: 0,
    top: 0,
    width: 0,
    height: 0,
    opacity: 0,
  });
  const [animate, setAnimate] = useState(false);
  // The tab and box last placed. It outlives the effect, which runs again
  // on each selection, so that run does not count as a layout change.
  const placedRef = useRef<{ tab: HTMLElement; box: IndicatorStyle } | null>(
    null
  );

  useEffect(() => {
    const list = listRef.current;
    const origin = originRef.current;
    if (!list || !origin) return;

    const updateIndicator = () => {
      const activeTab = list.querySelector<HTMLElement>(
        '[data-state="active"]'
      );
      if (!activeTab) {
        // No item is selected: hide the indicator, so that the next selection
        // does not slide in from a place that is no longer selected.
        // The placement can be gone already (a hidden list forgets it), so
        // the opacity does not depend on it.
        placedRef.current = null;
        setAnimate(false);
        setStyle((shown) =>
          shown.opacity === 0 ? shown : { ...shown, opacity: 0 }
        );
        return;
      }
      const tabRect = activeTab.getBoundingClientRect();
      if (tabRect.width === 0 && tabRect.height === 0) {
        placedRef.current = null;
        setAnimate(false);
        return;
      }
      const originRect = origin.getBoundingClientRect();
      const box: IndicatorStyle = {
        left:
          tabRect.left -
          originRect.left -
          origin.clientLeft +
          origin.scrollLeft,
        top: tabRect.top - originRect.top - origin.clientTop + origin.scrollTop,
        width: tabRect.width,
        height: tabRect.height,
        opacity: 1,
      };
      const placed = placedRef.current;
      if (
        placed?.tab === activeTab &&
        placed.box.left === box.left &&
        placed.box.top === box.top &&
        placed.box.width === box.width &&
        placed.box.height === box.height
      ) {
        return;
      }
      placedRef.current = { tab: activeTab, box };
      setAnimate(placed !== null && placed.tab !== activeTab);
      setStyle(box);
    };

    updateIndicator();

    const resizeObserver = new ResizeObserver(() => updateIndicator());
    resizeObserver.observe(list);
    list.querySelectorAll<HTMLElement>(itemSelector).forEach((tab) => {
      resizeObserver.observe(tab);
    });

    const mutationObserver = new MutationObserver((mutations) => {
      updateIndicator();
      for (const mutation of mutations) {
        for (const node of Array.from(mutation.addedNodes)) {
          if (node instanceof HTMLElement) resizeObserver.observe(node);
        }
      }
    });
    mutationObserver.observe(list, {
      attributes: true,
      childList: true,
      subtree: true,
      attributeFilter: ["data-state"],
    });

    return () => {
      mutationObserver.disconnect();
      resizeObserver.disconnect();
    };
    // The observers can miss a selection made in the same commit that
    // mounts the tabs, so each new selection measures again.
  }, [listRef, originRef, activeValue, itemSelector]);

  return { style, animate };
}

export interface ScrollState {
  canScrollLeft: boolean;
  canScrollRight: boolean;
  scrollLeft: () => void;
  scrollRight: () => void;
}

const SCROLL_TOLERANCE_PX = 1;
const SCROLL_AMOUNT_PX = 200;

/**
 * Tracks horizontal overflow state of a container and exposes scroll helpers
 * used by the optional scroll-arrow controls in TabsList.
 */
export function useHorizontalScroll(
  containerRef: React.RefObject<HTMLElement | null>,
  enabled: boolean
): ScrollState {
  const [canScrollLeft, setCanScrollLeft] = useState(false);
  const [canScrollRight, setCanScrollRight] = useState(false);

  const updateScrollState = useCallback(() => {
    const container = containerRef.current;
    if (!container) return;
    const { scrollLeft, scrollWidth, clientWidth } = container;
    const maxScroll = scrollWidth - clientWidth;
    const fromLeft =
      getComputedStyle(container).direction === "rtl"
        ? maxScroll + scrollLeft
        : scrollLeft;
    setCanScrollLeft(fromLeft > 0);
    setCanScrollRight(fromLeft < maxScroll - SCROLL_TOLERANCE_PX);
  }, [containerRef]);

  useEffect(() => {
    if (!enabled) return;
    const container = containerRef.current;
    if (!container) return;

    const rafId = requestAnimationFrame(updateScrollState);
    container.addEventListener("scroll", updateScrollState);
    const resizeObserver = new ResizeObserver(updateScrollState);
    resizeObserver.observe(container);
    Array.from(container.children).forEach((child) =>
      resizeObserver.observe(child)
    );
    const mutationObserver = new MutationObserver((mutations) => {
      updateScrollState();
      for (const mutation of mutations) {
        for (const node of Array.from(mutation.addedNodes)) {
          if (node instanceof HTMLElement) resizeObserver.observe(node);
        }
      }
    });
    mutationObserver.observe(container, { childList: true });

    return () => {
      cancelAnimationFrame(rafId);
      container.removeEventListener("scroll", updateScrollState);
      resizeObserver.disconnect();
      mutationObserver.disconnect();
    };
  }, [enabled, containerRef, updateScrollState]);

  const scrollLeft = useCallback(() => {
    containerRef.current?.scrollBy({
      left: -SCROLL_AMOUNT_PX,
      behavior: prefersReducedMotion() ? "auto" : "smooth",
    });
  }, [containerRef]);

  const scrollRight = useCallback(() => {
    containerRef.current?.scrollBy({
      left: SCROLL_AMOUNT_PX,
      behavior: prefersReducedMotion() ? "auto" : "smooth",
    });
  }, [containerRef]);

  return { canScrollLeft, canScrollRight, scrollLeft, scrollRight };
}
