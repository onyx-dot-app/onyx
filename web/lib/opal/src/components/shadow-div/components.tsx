"use client";

import React, { useState, useEffect, useCallback } from "react";
import { cn } from "@opal/utils";
import { spacingToRem } from "@opal/shared";
import type { Spacing } from "@opal/types";

type ShadowDirection = "top-and-bottom" | "top-only" | "bottom-only";

/**
 * How the edges fade. `"shadow"` paints translucent gradients over the
 * content; `"mask"` fades the content itself via mask-image, for surfaces
 * a painted gradient could not match.
 */
type ShadowDivVariant = "shadow" | "mask";

/** One variant for both edges, or one per edge. */
type ShadowDivVariants =
  | ShadowDivVariant
  | { top: ShadowDivVariant; bottom: ShadowDivVariant };

interface ShadowDivProps extends React.HTMLAttributes<HTMLDivElement> {
  /**
   * Height of each gradient, as a spacing step (`N / 4` rem).
   * Defaults to 6 (1.5rem).
   */
  shadowHeight?: Spacing;

  /**
   * Ref for the scrollable container (useful for programmatic scrolling)
   */
  scrollContainerRef?: React.RefObject<HTMLDivElement | null>;

  /**
   * Which edges get a shadow.
   * Defaults to both.
   */
  shadowDirection?: ShadowDirection;

  /**
   * How the edges fade: one variant for both, or one per edge (a shadow
   * under a pinned header, a mask at the open end).
   * Defaults to `"shadow"`.
   */
  variant?: ShadowDivVariants;

  /**
   * Class for the outer wrapper (e.g. flex sizing within a parent column).
   */
  containerClassName?: string;

  /**
   * An element inside the scroll area whose size changes re-check the
   * shadows. For content that overflows a child of fixed height: that child
   * keeps its size while the scroll area gets longer.
   */
  contentRef?: React.RefObject<HTMLElement | null>;
}

// A translucent black in both themes, so the gradients read as a shadow on
// any surface instead of matching one or lifting in dark mode.
const SHADOW_COLOR = "var(--shadow-dark-01)";

/**
 * ShadowDiv - A scrollable container with automatic top/bottom shadow indicators
 *
 * This component wraps content in a scrollable div and automatically displays
 * gradient shadows at the top and/or bottom to indicate there's more content
 * to scroll in those directions.
 *
 * @example
 * ```tsx
 * <ShadowDiv className="max-h-80">
 *   <div>Long content...</div>
 *   <div>More content...</div>
 * </ShadowDiv>
 * ```
 *
 * @example
 * // Only show bottom shadow
 * <ShadowDiv shadowDirection="bottom-only" className="max-h-80">
 *   <div>Content...</div>
 * </ShadowDiv>
 */
function ShadowDiv({
  shadowHeight = 6,
  scrollContainerRef,
  shadowDirection = "top-and-bottom",
  variant = "shadow",
  containerClassName,
  contentRef,
  className,
  children,
  style,
  ...props
}: ShadowDivProps) {
  const [showTopShadow, setShowTopShadow] = useState(false);
  const [showBottomShadow, setShowBottomShadow] = useState(false);
  const [overflowing, setOverflowing] = useState(false);
  const internalRef = React.useRef<HTMLDivElement>(null);
  const containerRef = scrollContainerRef || internalRef;

  const showTop = shadowDirection !== "bottom-only";
  const showBottom = shadowDirection !== "top-only";
  const topVariant = typeof variant === "string" ? variant : variant.top;
  const bottomVariant = typeof variant === "string" ? variant : variant.bottom;

  const checkScroll = useCallback(() => {
    const container = (scrollContainerRef || internalRef).current;
    if (!container) return;

    setOverflowing(container.scrollHeight - container.clientHeight > 1);

    if (showTop) {
      setShowTopShadow(container.scrollTop > 1);
    }

    if (showBottom) {
      const hasMoreBelow =
        container.scrollHeight - container.scrollTop - container.clientHeight >
        1;
      setShowBottomShadow(hasMoreBelow);
    }
  }, [scrollContainerRef, showTop, showBottom]);

  useEffect(() => {
    const container = containerRef.current;
    if (!container) return;

    checkScroll();

    container.addEventListener("scroll", checkScroll);
    // A capped container keeps its size while its content grows, so watch
    // the children too, and the children added later.
    const resizeObserver = new ResizeObserver(checkScroll);
    resizeObserver.observe(container);
    Array.from(container.children).forEach((child) =>
      resizeObserver.observe(child)
    );
    if (contentRef?.current) resizeObserver.observe(contentRef.current);
    const mutationObserver = new MutationObserver((records) => {
      records.forEach((record) =>
        record.addedNodes.forEach((node) => {
          if (node instanceof Element) resizeObserver.observe(node);
        })
      );
      checkScroll();
    });
    mutationObserver.observe(container, { childList: true });

    return () => {
      container.removeEventListener("scroll", checkScroll);
      resizeObserver.disconnect();
      mutationObserver.disconnect();
    };
  }, [containerRef, contentRef, checkScroll]);

  const fadeHeight = spacingToRem(shadowHeight);
  // The mask fades only the edges that use it; a painted edge stays opaque.
  const masksTop = topVariant === "mask" && showTop;
  const masksBottom = bottomVariant === "mask" && showBottom;
  const topFade = masksTop && showTopShadow ? fadeHeight : "0px";
  const bottomFade = masksBottom && showBottomShadow ? fadeHeight : "0px";
  const maskImage = `linear-gradient(to bottom, transparent 0, black ${topFade}, black calc(100% - ${bottomFade}), transparent 100%)`;

  return (
    <div className={cn("relative min-h-0 flex flex-col", containerClassName)}>
      <div
        ref={containerRef}
        className={cn("overflow-y-auto", className)}
        // Lets a caller style the container only while it has content to
        // scroll, e.g. `data-[overflowing]:overscroll-contain`.
        data-overflowing={overflowing || undefined}
        style={
          masksTop || masksBottom
            ? { ...style, maskImage, WebkitMaskImage: maskImage }
            : style
        }
        {...props}
      >
        {children}
      </div>

      {topVariant === "shadow" && showTop && (
        <div
          className={cn(
            "absolute top-0 start-0 end-0 pointer-events-none transition-opacity duration-150",
            showTopShadow ? "opacity-100" : "opacity-0"
          )}
          style={{
            height: fadeHeight,
            background: `linear-gradient(to bottom, ${SHADOW_COLOR}, transparent)`,
          }}
        />
      )}

      {bottomVariant === "shadow" && showBottom && (
        <div
          className={cn(
            "absolute bottom-0 start-0 end-0 pointer-events-none transition-opacity duration-150",
            showBottomShadow ? "opacity-100" : "opacity-0"
          )}
          style={{
            height: fadeHeight,
            background: `linear-gradient(to top, ${SHADOW_COLOR}, transparent)`,
          }}
        />
      )}
    </div>
  );
}

export {
  ShadowDiv,
  type ShadowDivProps,
  type ShadowDirection,
  type ShadowDivVariant,
  type ShadowDivVariants,
};
