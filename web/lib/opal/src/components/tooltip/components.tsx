"use client";

import "@opal/components/tooltip/styles.css";
import { useEffect, useRef, useState } from "react";
import { flushSync } from "react-dom";
import * as TooltipPrimitive from "@radix-ui/react-tooltip";
import type { RichStr } from "@opal/types";
import { Text } from "@opal/components";
import { isRichStr } from "@opal/components/text/InlineMarkdown";
import { cn } from "@opal/utils";
import { AncestorDimsBoundary } from "@opal/core/disabled/context";

/**
 * Which side of the trigger the tooltip appears on. `start` and `end` are
 * logical: in a right-to-left layout `start` is the right side.
 */
type TooltipSide = "top" | "bottom" | "start" | "end";
/**
 * Where the tooltip sits along its side. `follow` slides it to stay level
 * with the pointer: vertically for `start`/`end` sides, horizontally for
 * `top`/`bottom`. For a tall or wide trigger, such as a block of items.
 */
type TooltipAlign = "start" | "center" | "end" | "follow";

interface TooltipProps {
  tone?: "default" | "neutral";
  /**
   * Tooltip content shown on hover. When `undefined`, the tooltip is not
   * rendered and children are returned as-is.
   *
   * - `string` or `RichStr` — rendered via `Text` with consistent styling.
   * - `ReactNode` — rendered as-is for custom tooltip content.
   */
  tooltip?: React.ReactNode | RichStr;

  /** Which side the tooltip appears on. @default "end" */
  side?: TooltipSide;

  /** Alignment along the tooltip's side axis. @default "center" */
  align?: TooltipAlign;

  /**
   * Shows nothing on hover, but keeps the trigger in place.
   *
   * Use this when the children hold state that is tied to the node: a ref
   * that a measurement reads, a running animation, or focus. Dropping
   * `tooltip` instead returns `children` bare, and the change of tree shape
   * remounts them.
   */
  suppressed?: boolean;

  /**
   * Shows the tooltip from a hover the caller tracks itself, for a hover area
   * larger than the trigger: an input whose whole row shows its reason. Radix's
   * own hover and focus are then ignored. Keep it set for the tooltip's life.
   */
  open?: boolean;

  /**
   * Radix's own open state, for a caller that sets `open` and also needs the
   * plain hover (e.g. to show it from either). Without `open` it is not needed.
   */
  onOpenChange?: (open: boolean) => void;

  /**
   * Delay in milliseconds before the tooltip appears on hover.
   * Passed to `TooltipPrimitive.Root`.
   */
  delayDuration?: number;

  /** Distance in pixels between the trigger and the tooltip. @default 4 */
  sideOffset?: number;

  /**
   * Children to wrap. Must be a single element compatible with Radix
   * `asChild` (i.e. a DOM element or a component that forwards refs).
   */
  children: React.ReactElement;
}

/** Whether the page reads right to left. The root layout sets `dir`. */
function isRtl(): boolean {
  return (
    typeof document !== "undefined" && document.documentElement.dir === "rtl"
  );
}

/**
 * Keeps the tooltip open on a press of a disabled control inside the trigger.
 * Radix closes on the trigger's pointer down and click, and skips that for a
 * prevented event. A disabled control's tooltip gives the reason, so a press
 * (including a click on its label) shows it until blur or the pointer leaves.
 * A link keeps its native action: an `allowClick` region stays clickable.
 */
function keepOpenOnDisabledPress(event: React.SyntheticEvent<HTMLElement>) {
  const target = event.target;
  if (!(target instanceof Element)) return;
  if (target.closest("a[href]")) return;
  const disabledElement = target.closest('[aria-disabled="true"]');
  if (disabledElement && event.currentTarget.contains(disabledElement)) {
    event.preventDefault();
  }
}

/** Radix positions by physical side, so `start` and `end` follow `dir`. */
function physicalSide(side: TooltipSide): "top" | "bottom" | "left" | "right" {
  if (side === "top" || side === "bottom") return side;
  return (side === "start") !== isRtl() ? "left" : "right";
}

// Whether the last input was a pointer's. Focus that comes after it is not
// the keyboard's: a menu that closes on a click gives focus back to its
// trigger. `:focus-visible` is not used, because jsdom never matches it.
let pointerInput = false;
if (typeof document !== "undefined") {
  document.addEventListener("pointerdown", () => (pointerInput = true), true);
  document.addEventListener("keydown", () => (pointerInput = false), true);
}

interface ClosingTooltipEscapeProps {
  contentRef: React.RefObject<HTMLDivElement | null>;
  /** Unmounts the tooltip. */
  onEscape: () => void;
}

/**
 * Ends a tooltip's exit animation on Escape. Radix gives Escape to its top
 * layer only, and a tooltip is a layer until it unmounts, so a tooltip that
 * fades out would take the Escape that belongs to the modal below it. The
 * listener is on `window`, which runs before Radix's on `document`.
 */
function ClosingTooltipEscape({
  contentRef,
  onEscape,
}: ClosingTooltipEscapeProps) {
  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key !== "Escape") return;
      if (contentRef.current?.dataset.state !== "closed") return;
      flushSync(onEscape);
    };
    window.addEventListener("keydown", onKeyDown, true);
    return () => window.removeEventListener("keydown", onKeyDown, true);
  }, [contentRef, onEscape]);
  return null;
}

/**
 * A minimal tooltip wrapper that shows content on hover.
 *
 * Renders nothing extra when `tooltip` is `undefined` — just passes children
 * through. When `tooltip` is provided, wraps children with a Radix tooltip.
 *
 * Hover is Radix's to track. There is deliberately no controlled `open`: Radix
 * drops any open change that already matches the value it was given, so a
 * caller that gates `open` on something other than the hover state stops
 * hearing about closes and holds a hover that ended. Use `suppressed` to turn
 * a tooltip off instead. `open` is only for a hover the caller tracks itself;
 * `onOpenChange` then only reports Radix's own hover, never gates it.
 *
 * @example
 * ```tsx
 * import { Tooltip } from "@opal/components";
 *
 * <Tooltip tooltip="Delete this item">
 *   <Button icon={SvgTrash} />
 * </Tooltip>
 *
 * // Off for now, but the trigger stays put
 * <Tooltip tooltip="Rename" suppressed={!isCollapsed}>
 *   <Button icon={SvgEdit} />
 * </Tooltip>
 * ```
 */
function Tooltip({
  tone = "default",
  tooltip,
  side = "end",
  align = "center",
  suppressed,
  open,
  onOpenChange,
  delayDuration,
  sideOffset = 4,
  children,
}: TooltipProps) {
  const [pointerOffset, setPointerOffset] = useState<number | null>(null);
  const [contentSize, setContentSize] = useState<number>(0);
  const contentRef = useRef<HTMLDivElement>(null);
  // A new key unmounts a tooltip that is closing.
  const [contentKey, setContentKey] = useState(0);
  const alongY: boolean = side === "start" || side === "end";

  if (tooltip == null) return children;

  function trackPointer(event: React.PointerEvent<HTMLElement>) {
    const rect = event.currentTarget.getBoundingClientRect();
    setPointerOffset(
      alongY
        ? event.clientY - rect.top
        : isRtl()
          ? rect.right - event.clientX
          : event.clientX - rect.left
    );
    const content = contentRef.current;
    if (content) {
      setContentSize(alongY ? content.offsetHeight : content.offsetWidth);
    }
  }

  // Aligned to the trigger's start, then moved so the tooltip's middle
  // meets the pointer. Radix still shifts it back into view at an edge.
  const following: boolean = align === "follow" && pointerOffset !== null;

  const content =
    typeof tooltip === "string" || isRichStr(tooltip) ? (
      <Text font="secondary-body" color="inherit" as="p">
        {tooltip}
      </Text>
    ) : (
      tooltip
    );

  return (
    <TooltipPrimitive.Root
      open={open}
      onOpenChange={onOpenChange}
      delayDuration={delayDuration}
      disableHoverableContent={suppressed}
    >
      <TooltipPrimitive.Trigger
        asChild
        // Radix skips its open handler for a prevented event. Otherwise a
        // suppressed tooltip still opens in Radix's state, on hover or on
        // focus, which closes any other open tooltip.
        onPointerMove={
          suppressed
            ? (event) => event.preventDefault()
            : align === "follow"
              ? trackPointer
              : undefined
        }
        // Focus opens the tooltip only for the keyboard. Focus that code
        // gives back after a pointer action, such as a closed menu to its
        // trigger, must not open it.
        onFocus={(event) => {
          if (suppressed || pointerInput) {
            event.preventDefault();
          }
        }}
        onPointerDown={keepOpenOnDisabledPress}
        onClick={keepOpenOnDisabledPress}
      >
        {children}
      </TooltipPrimitive.Trigger>
      {!suppressed && (
        <TooltipPrimitive.Portal key={contentKey}>
          <TooltipPrimitive.Content
            ref={contentRef}
            className={cn("opal-tooltip", tone === "default" && "dark")}
            data-tone={tone}
            side={physicalSide(side)}
            // Until the pointer moves, a follower sits centered.
            align={following ? "start" : align === "follow" ? "center" : align}
            alignOffset={
              following ? (pointerOffset ?? 0) - contentSize / 2 : undefined
            }
            sideOffset={sideOffset}
          >
            <AncestorDimsBoundary>{content}</AncestorDimsBoundary>
            <ClosingTooltipEscape
              contentRef={contentRef}
              onEscape={() => setContentKey((key) => key + 1)}
            />
          </TooltipPrimitive.Content>
        </TooltipPrimitive.Portal>
      )}
    </TooltipPrimitive.Root>
  );
}

export { Tooltip, type TooltipProps, type TooltipSide, type TooltipAlign };
