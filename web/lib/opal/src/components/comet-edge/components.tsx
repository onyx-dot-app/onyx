"use client";

import "@opal/components/comet-edge/styles.css";
import React, { useLayoutEffect, useRef, useState } from "react";
import { cn } from "@opal/utils";

/** Segments of the trail; more is smoother. */
const TRAIL_SEGMENTS = 12;
/** The trail's length, as a share of the border (`pathLength` is 100). */
const TRAIL_LENGTH = 24;
const SEGMENT = TRAIL_LENGTH / TRAIL_SEGMENTS;
/** Seconds per lap. */
const LAP_SECONDS = 3.6;

interface CometEdgeProps {
  /** The comet travels the border while true, and fades out when false. @default true */
  active?: boolean;
  /**
   * One element with rounded corners that takes children. The comet draws on
   * its border, with its rounding. It must not scroll: put the comet on the
   * element around a scrolling one.
   */
  children: React.ReactElement<{
    className?: string;
    children?: React.ReactNode;
  }>;
}

/**
 * A comet that travels the border of its child, for a card that waits on the
 * user. It adds no wrapper: it puts an SVG inside its one child.
 *
 * The comet is a dash on a `rect` with `pathLength={100}`, so it moves at the
 * same speed along every side. Its trail is a row of dashes behind the head,
 * each fainter than the one before it.
 *
 * @example
 * ```tsx
 * <CometEdge active={waiting}>
 *   <div className="rounded-12">…</div>
 * </CometEdge>
 * ```
 */
function CometEdge({ active = true, children }: CometEdgeProps) {
  const svgRef = useRef<SVGSVGElement>(null);
  const [radius, setRadius] = useState(0);
  // The child's own rounding, so the comet follows its corners.
  useLayoutEffect(() => {
    const host = svgRef.current?.parentElement;
    if (!host) return;
    setRadius(parseFloat(getComputedStyle(host).borderTopLeftRadius) || 0);
  }, []);

  const comet = (
    <svg
      ref={svgRef}
      aria-hidden
      className="opal-comet-edge-svg"
      data-comet-active={active || undefined}
    >
      {Array.from({ length: TRAIL_SEGMENTS }, (_, index) => (
        <rect
          key={index}
          x="0"
          y="0"
          width="100%"
          height="100%"
          rx={radius}
          ry={radius}
          pathLength={100}
          strokeDasharray={`${SEGMENT} ${100 - SEGMENT}`}
          style={{
            // The head is the last segment: the furthest ahead and the
            // brightest. The tail fades out behind it.
            opacity: ((index + 1) / TRAIL_SEGMENTS) ** 2,
            animationDelay: `${-((index * SEGMENT) / 100) * LAP_SECONDS}s`,
            animationDuration: `${LAP_SECONDS}s`,
          }}
        />
      ))}
    </svg>
  );

  return React.cloneElement(children, {
    className: cn(children.props.className, "opal-comet-edge"),
    children: (
      <>
        {children.props.children}
        {comet}
      </>
    ),
  });
}

export { CometEdge, type CometEdgeProps };
