"use client";

import {
  type KeyboardEvent,
  type PointerEvent,
  type ReactNode,
  useRef,
  useState,
} from "react";
import { Card } from "@opal/components";
import { Section } from "@opal/layouts/general/components";
import { cn } from "@opal/utils";

const REM = 16;
const DEFAULT_ASIDE_REM = 10;
const MIN_ASIDE_REM = 8;
// The main pane keeps at least this much room.
const MIN_MAIN_REM = 16;
const KEY_STEP_REM = 1;

interface SplitCardProps {
  /** The narrow pane at the start, such as a list of files. Without it,
   * the card has only the wide pane. */
  aside?: ReactNode;
  /** The wide pane, such as a viewer of the selected item. */
  children: ReactNode;
  /** Minimum height of the card, in rem. */
  minHeight?: number;
  /** Fill the parent's height, with each pane scrolling on its own. */
  fill?: boolean;
  /** Take the window's height less this many rem, with each pane scrolling
   * on its own, so the card ends at the bottom of a page. It is never
   * shorter than `minHeight`. */
  windowOffset?: number;
  /** Let the user drag the divider to resize the aside. */
  resizable?: boolean;
  /** The divider's accessible name, when `resizable`. */
  resizeLabel?: string;
  /** Starting width of the aside, in rem, when `resizable`. */
  asideWidth?: number;
}

/** A bordered card in two panes: a narrow aside beside a wide main pane,
 * stacked on small screens. */
function SplitCard({
  aside,
  children,
  minHeight,
  fill: fillParent,
  windowOffset,
  resizable,
  resizeLabel,
  asideWidth = DEFAULT_ASIDE_REM,
}: SplitCardProps) {
  const rowRef = useRef<HTMLDivElement>(null);
  const drag = useRef<{ x: number; rem: number } | null>(null);
  const [asideRem, setAsideRem] = useState(asideWidth);
  const fill = fillParent || windowOffset !== undefined;
  const scroll = fill ? "min-h-0 overflow-y-auto" : "";

  function clamp(rem: number): number {
    const row = rowRef.current?.getBoundingClientRect().width ?? 0;
    const max = Math.max(MIN_ASIDE_REM, row / REM - MIN_MAIN_REM);
    return Math.min(max, Math.max(MIN_ASIDE_REM, rem));
  }

  // The aside grows toward the end side, which is the left in RTL.
  function endward(dx: number): number {
    const rtl =
      rowRef.current && getComputedStyle(rowRef.current).direction === "rtl";
    return rtl ? -dx : dx;
  }

  function onPointerDown(event: PointerEvent<HTMLDivElement>) {
    event.currentTarget.setPointerCapture(event.pointerId);
    drag.current = { x: event.clientX, rem: asideRem };
  }

  function onPointerMove(event: PointerEvent<HTMLDivElement>) {
    if (!drag.current) return;
    const dx = endward(event.clientX - drag.current.x);
    setAsideRem(clamp(drag.current.rem + dx / REM));
  }

  function onPointerUp() {
    drag.current = null;
  }

  function onKeyDown(event: KeyboardEvent<HTMLDivElement>) {
    const step = { ArrowRight: KEY_STEP_REM, ArrowLeft: -KEY_STEP_REM }[
      event.key
    ];
    if (step === undefined) return;
    event.preventDefault();
    setAsideRem((rem) => clamp(rem + endward(step)));
  }

  const card = (
    <Card
      border="solid"
      rounding={4}
      padding={0}
      height={fill ? "full" : "fit"}
    >
      <Section
        ref={rowRef}
        flexDirection="row"
        alignItems="stretch"
        height={fill ? "full" : "auto"}
        gap={0}
        minHeight={minHeight}
        className="max-sm:flex-col"
      >
        {aside !== undefined && (
          <>
            <Section
              justifyContent="between"
              alignItems="stretch"
              width="auto"
              height="auto"
              gap={1}
              padding={1}
              basis={resizable ? asideRem : undefined}
              className={cn(
                "min-w-0 shrink-0 overflow-x-hidden border-e border-border-01 max-sm:max-h-40 max-sm:basis-auto max-sm:overflow-y-auto max-sm:border-e-0 max-sm:border-b",
                !resizable && "basis-40",
                scroll
              )}
            >
              {aside}
            </Section>
            {resizable && (
              <div className="relative w-0 max-sm:hidden">
                <div
                  role="separator"
                  aria-orientation="vertical"
                  aria-label={resizeLabel}
                  aria-valuenow={Math.round(asideRem * REM)}
                  tabIndex={0}
                  className="absolute inset-y-0 -start-1 z-10 w-2 cursor-col-resize hover:bg-border-02 focus-visible:bg-border-03 active:bg-border-03"
                  onPointerDown={onPointerDown}
                  onPointerMove={onPointerMove}
                  onPointerUp={onPointerUp}
                  onPointerCancel={onPointerUp}
                  onDoubleClick={() => setAsideRem(asideWidth)}
                  onKeyDown={onKeyDown}
                />
              </div>
            )}
          </>
        )}
        <Section
          justifyContent="start"
          alignItems="stretch"
          height="auto"
          gap={2}
          padding={2}
          grow={1}
          className={cn("min-w-0", scroll)}
        >
          {children}
        </Section>
      </Section>
    </Card>
  );
  if (windowOffset === undefined) return card;
  return (
    <div
      style={{
        height: `calc(100dvh - ${windowOffset}rem)`,
        minHeight: minHeight === undefined ? undefined : `${minHeight}rem`,
      }}
    >
      {card}
    </div>
  );
}

export { SplitCard, type SplitCardProps };
