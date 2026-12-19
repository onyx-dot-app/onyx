"use client";

import {
  type ReactNode,
  type TransitionEvent,
  useLayoutEffect,
  useRef,
  useState,
} from "react";
import { cn } from "@opal/utils";
import { useEscapeInterrupt } from "@/hooks/useEscapeInterrupt";

// Without a reserve, the open panel is `width` rem wide where its host places it.
// With one, the panel sits over the end of the nearest positioned ancestor,
// such as the app's workspace row, and a change of width never moves it.
type SidePanelPlacement =
  | {
      reserve?: undefined;
      covers?: undefined;
      // The open width in rem. Default 25.
      width?: number;
      className?: string;
    }
  | {
      reserve: number;
      covers: boolean;
      width?: undefined;
      className?: undefined;
    };

type SidePanelProps = SidePanelPlacement & {
  open: boolean;
  // Escape in the panel: closes it, or steps back inside it
  onEscape: () => void;
  // Moves focus into the panel when it opens; a host that places focus
  // itself turns this off
  focusOnOpen?: boolean;
  shows?: string;
  children: ReactNode;
};

type PanelShape = "closed" | "beside" | "covers";

/**
 * A side panel, such as chat's Sources and Files. A closed panel is inert and hidden
 * once it has shut: not focusable and not announced.
 * Escape in it calls `onEscape`, and closing returns focus to the element
 * that had it when the panel opened, or that last switched what it shows.
 * The width slides on open, close and a switch to or from covering the
 * page, at the sidebar's fold duration. A change of reserve alone, such as a
 * window resize, applies in one frame.
 */
export function SidePanel({
  open,
  onEscape,
  reserve,
  covers,
  width,
  focusOnOpen = true,
  shows,
  className,
  children,
}: SidePanelProps) {
  const shape: PanelShape = !open ? "closed" : covers ? "covers" : "beside";
  const [slidShape, setSlidShape] = useState(shape);
  const [sliding, setSliding] = useState(false);
  if (slidShape !== shape) {
    setSlidShape(shape);
    setSliding(true);
  }
  const endSlide = (event: TransitionEvent<HTMLDivElement>) => {
    if (event.target === event.currentTarget && event.propertyName === "width")
      setSliding(false);
  };

  const panelRef = useRef<HTMLDivElement>(null);
  const openerRef = useRef<HTMLElement | null>(null);
  const wasOpenRef = useRef(open);
  const shownRef = useRef(shows);

  // A layout effect, so it records the opener before a host's layout effect
  // moves focus into the panel, as a panel that covers the page does
  useLayoutEffect(() => {
    const panel = panelRef.current;
    const wasOpen = wasOpenRef.current;
    wasOpenRef.current = open;
    const switched = shownRef.current !== shows;
    shownRef.current = shows;
    if (!panel) return;
    if (open === wasOpen) {
      const focused = document.activeElement;
      if (
        open &&
        switched &&
        focused instanceof HTMLElement &&
        focused !== document.body &&
        !panel.contains(focused)
      )
        openerRef.current = focused;
      return;
    }
    if (open) {
      const focused = document.activeElement;
      openerRef.current = focused instanceof HTMLElement ? focused : null;
      if (focusOnOpen) panel.focus({ preventScroll: true });
      return;
    }
    const opener = openerRef.current;
    openerRef.current = null;
    // Only when focus was in the panel, which an inert panel drops
    const focused = document.activeElement;
    if (
      opener?.isConnected &&
      (focused === null || focused === document.body || panel.contains(focused))
    ) {
      opener.focus({ preventScroll: true });
    }
  }, [open, focusOnOpen, shows]);

  // Esc closes only the top layer: a dialog that the panel opened first.
  useEscapeInterrupt({
    enabled: open,
    onInterrupt: onEscape,
    within: panelRef,
  });

  const panel = (
    <div
      ref={panelRef}
      tabIndex={-1}
      inert={!open}
      onTransitionEnd={endSlide}
      className={cn(
        "overflow-hidden h-full outline-none",
        reserve !== undefined && "absolute inset-y-0 end-0 z-20",
        open
          ? cn(
              "visible",
              sliding &&
                "transition-[width] ease-in-out duration-(--duration-sidebar-fold) motion-reduce:transition-none",
              reserve === undefined && width === undefined && "w-100"
            )
          : cn(
              "w-0 invisible",
              sliding &&
                "transition-[width,visibility] ease-in-out duration-(--duration-sidebar-fold) motion-reduce:transition-none"
            ),
        className
      )}
      style={
        !open
          ? undefined
          : reserve !== undefined
            ? { width: covers ? "100%" : reserve }
            : width !== undefined
              ? { width: `${width}rem` }
              : undefined
      }
    >
      {reserve !== undefined ? (
        // At the reserve's width and on the panel's end edge, so an open or
        // close slide reveals the content instead of laying it out again on
        // each frame. A slide to or from covering the page changes its width.
        // The same element in each shape, so the content stays mounted.
        <div
          className="absolute inset-y-0 end-0"
          style={{ width: covers ? "100%" : reserve }}
        >
          {children}
        </div>
      ) : (
        children
      )}
    </div>
  );
  if (reserve === undefined) return panel;
  return (
    <div
      className={cn(
        "h-full",
        sliding &&
          "transition-[width] ease-in-out duration-(--duration-sidebar-fold) motion-reduce:transition-none"
      )}
      style={{ width: open ? reserve : 0 }}
    >
      {panel}
    </div>
  );
}
