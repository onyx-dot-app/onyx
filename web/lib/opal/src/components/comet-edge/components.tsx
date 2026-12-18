"use client";

import "@opal/components/comet-edge/styles.css";
import React, { useEffect, useRef } from "react";
import { cn, prefersReducedMotion } from "@opal/utils";

/** The trail's length, as a share of the border. */
const TRAIL_SHARE = 0.4;
/** Seconds per lap. */
const LAP_SECONDS = 3.6;
/** The trail is drawn in steps of this many CSS pixels. */
const STEP_PX = 1;

interface Box {
  width: number;
  height: number;
  radius: number;
}

/** The border's length: a rectangle with rounded corners, drawn on the
 * centre of its 1px line. */
function perimeter({ width, height, radius }: Box): number {
  return (
    2 * (width - 2 * radius) + 2 * (height - 2 * radius) + 2 * Math.PI * radius
  );
}

/** The point at `distance` along the border, clockwise from the top start
 * of the top edge. */
function pointAt(box: Box, distance: number): [number, number] {
  const { width: w, height: h, radius: r } = box;
  const top = w - 2 * r;
  const side = h - 2 * r;
  const arc = (Math.PI / 2) * r;
  let d = ((distance % perimeter(box)) + perimeter(box)) % perimeter(box);
  // [length, point at a distance t into the part]
  const parts: [number, (t: number) => [number, number]][] = [
    [top, (t) => [r + t, 0]],
    [arc, (t) => corner(w - r, r, -Math.PI / 2 + t / r)],
    [side, (t) => [w, r + t]],
    [arc, (t) => corner(w - r, h - r, t / r)],
    [top, (t) => [w - r - t, h]],
    [arc, (t) => corner(r, h - r, Math.PI / 2 + t / r)],
    [side, (t) => [0, h - r - t]],
    [arc, (t) => corner(r, r, Math.PI + t / r)],
  ];
  for (const [length, at] of parts) {
    if (d <= length) return at(d);
    d -= length;
  }
  return [r, 0];

  function corner(cx: number, cy: number, angle: number): [number, number] {
    return [cx + r * Math.cos(angle), cy + r * Math.sin(angle)];
  }
}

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
 * user. It adds no wrapper: it puts a canvas inside its one child.
 *
 * Each frame draws the trail behind the head in 1px steps, each fainter than
 * the one before it, so the trail fades continuously and follows the corners.
 * The head moves the same distance per second on every side.
 *
 * @example
 * ```tsx
 * <CometEdge active={waiting}>
 *   <div className="rounded-12">…</div>
 * </CometEdge>
 * ```
 */
function CometEdge({ active = true, children }: CometEdgeProps) {
  const canvasRef = useRef<HTMLCanvasElement>(null);
  // The head's distance along the border. It moves by the distance travelled
  // each frame, so a change of size (a card that opens) does not move it. It
  // outlives the effect, so the comet fades out where it stopped.
  const headRef = useRef(0);

  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- draws on the canvas each animation frame, and follows the host's size and the reduced-motion preference
  useEffect(() => {
    const canvas = canvasRef.current;
    const host = canvas?.parentElement;
    const context = canvas?.getContext("2d");
    if (!canvas || !host || !context) return;

    let box: Box = { width: 0, height: 0, radius: 0 };
    let lastTime: number | null = null;
    const resize = () => {
      const ratio = window.devicePixelRatio || 1;
      const { width, height } = host.getBoundingClientRect();
      canvas.width = Math.round(width * ratio);
      canvas.height = Math.round(height * ratio);
      // The line's centre sits 0.5px inside the edge.
      const radius =
        parseFloat(getComputedStyle(host).borderTopLeftRadius) || 0;
      box = {
        width: width - 1,
        height: height - 1,
        radius: Math.max(
          0,
          Math.min(radius - 0.5, (width - 1) / 2, (height - 1) / 2)
        ),
      };
      context.setTransform(ratio, 0, 0, ratio, 0.5 * ratio, 0.5 * ratio);
    };

    const draw = () => {
      const { width, height } = canvas;
      context.save();
      context.setTransform(1, 0, 0, 1, 0, 0);
      context.clearRect(0, 0, width, height);
      context.restore();
      const length = perimeter(box);
      if (length <= 0) return;
      const trail = length * TRAIL_SHARE;
      // The canvas's `color` is the comet's colour, resolved from CSS.
      context.strokeStyle = getComputedStyle(canvas).color;
      context.lineWidth = 1;
      // Square ends, so the 1px steps meet without overlapping.
      context.lineCap = "butt";
      let [x, y] = pointAt(box, headRef.current);
      for (let behind = STEP_PX; behind <= trail; behind += STEP_PX) {
        const [nx, ny] = pointAt(box, headRef.current - behind);
        // Brightest at the head, fading to nothing at the trail's end.
        context.globalAlpha = (1 - behind / trail) ** 2;
        context.beginPath();
        context.moveTo(x, y);
        context.lineTo(nx, ny);
        context.stroke();
        x = nx;
        y = ny;
      }
    };

    resize();
    // A resize clears the canvas, so draw at once: no blank frame while a
    // card opens or closes.
    const observer = new ResizeObserver(() => {
      resize();
      draw();
    });
    observer.observe(host);

    // The canvas fades out when inactive, so it keeps the current frame.
    if (!active) {
      draw();
      return () => observer.disconnect();
    }

    let frame: number | null = null;
    const tick = (time: number) => {
      const length = perimeter(box);
      if (lastTime !== null && length > 0) {
        const travelled = ((time - lastTime) / 1000 / LAP_SECONDS) * length;
        headRef.current = (headRef.current + travelled) % length;
      }
      lastTime = time;
      draw();
      frame = requestAnimationFrame(tick);
    };
    // Reduced motion stops the comet on a still frame. The preference can
    // change while the comet shows.
    const update = () => {
      if (!prefersReducedMotion()) {
        if (frame === null) frame = requestAnimationFrame(tick);
        return;
      }
      if (frame !== null) cancelAnimationFrame(frame);
      frame = null;
      lastTime = null;
      draw();
    };
    update();
    const motionQuery =
      typeof window.matchMedia === "function"
        ? window.matchMedia("(prefers-reduced-motion: reduce)")
        : null;
    motionQuery?.addEventListener("change", update);
    const motionObserver = new MutationObserver(update);
    motionObserver.observe(document.documentElement, {
      attributes: true,
      attributeFilter: ["data-motion"],
    });
    return () => {
      if (frame !== null) cancelAnimationFrame(frame);
      motionQuery?.removeEventListener("change", update);
      motionObserver.disconnect();
      observer.disconnect();
    };
  }, [active]);

  return React.cloneElement(children, {
    className: cn(children.props.className, "opal-comet-edge"),
    children: (
      <>
        {children.props.children}
        <canvas
          ref={canvasRef}
          aria-hidden
          className="opal-comet-edge-canvas"
          data-comet-active={active || undefined}
        />
      </>
    ),
  });
}

export { CometEdge, type CometEdgeProps };
