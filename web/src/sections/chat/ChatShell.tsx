"use client";

import { useLayoutEffect, useRef, useState, type ReactNode } from "react";
import { useTranslations } from "next-intl";
import { Button, Presence } from "@opal/components";
import { SvgChevronDown } from "@opal/icons";
import { usePublishedHeight } from "@opal/hooks";
import { Section } from "@opal/layouts";
import { cn, prefersReducedMotion } from "@opal/utils";
import { CHAT_COLUMN_WIDTH } from "@/lib/chat/layout";
import { useAppBackground } from "@/providers/AppBackgroundProvider";

/** The shell's grid rows: what sits above and below the composer. */
export type ChatShellRows = "chat" | "search" | "project" | "welcome";

// minmax(0, 1fr) (instead of "1fr") lets the single column shrink to the
// grid's width. A bare "1fr" is minmax(auto, 1fr), whose auto minimum is the
// content's min-content — wide content (e.g. the onboarding cards) would
// otherwise blow the column past the viewport and clip the right edge.
const ROWS_CLASS: Record<ChatShellRows, string> = {
  chat: "grid-rows-[1fr_auto_0fr]",
  search: "grid-rows-[0fr_auto_1fr]",
  project: "grid-rows-[auto_auto_1fr]",
  welcome: "grid-rows-[1fr_auto_1fr]",
};

// The bottom row prefers half the page less half the input bar's resting
// height so short steps keep the bar centered as on the plain welcome screen,
// and shrinks to 0 before tall steps scroll.
const ONBOARDING_BOTTOM_CLASS = {
  chat: "flex-[0_10000_calc(50%-2.75rem)]",
  search: "flex-[0_10000_calc(50%-1.375rem)]",
} as const;

// The glide of the composer between two layouts: it leaves its place and
// comes to rest gently.
const GLIDE: KeyframeAnimationOptions = {
  duration: 280,
  easing: "ease-in-out",
};

function translateY(element: HTMLElement): number {
  const transform = getComputedStyle(element).transform;
  // jsdom has no matrix, and gives no transform
  if (!transform || transform === "none") return 0;
  if (typeof DOMMatrixReadOnly === "undefined") return 0;
  return new DOMMatrixReadOnly(transform).m42;
}

// The composer row's side gutter. Section sets its own padding inline, so the
// responsive gutter takes precedence.
const SIDE_GUTTER = "px-2! sm:px-4!";

interface JumpToLatest {
  show: boolean;
  onClick: () => void;
  /** Why to return, as the button's text. Without it the button is an icon. */
  reason?: string;
}

export interface ChatShellProps {
  /** The page shows a chat: the composer row lies over the transcript's end
   *  and keeps the 14px below it. */
  inChat: boolean;
  /** The wide chat column. */
  wide?: boolean;
  /** The grid's rows. Ignored while onboarding lays out the page. */
  rows?: ChatShellRows;
  /** Onboarding lays the cells out as a flex column, for the chat or the
   *  search composer. */
  onboarding?: keyof typeof ONBOARDING_BOTTOM_CLASS;
  /** The chat. Its cell is the whole shell, so the messages scroll under the
   *  composer, and a chat that leaves keeps its place while it fades. */
  transcript?: ReactNode;
  /** The page above the composer, such as a project's details. */
  top?: ReactNode;
  /** What comes in from the agent (a waiting request's card, read-aloud),
   *  first in the composer's column: over the model selector's row, which
   *  separates it from what goes out. */
  ingress?: ReactNode;
  /** The row over the input bar: the greeting and the model selector. It is
   *  the composer's own, so it moves with it. The shell sets its distance
   *  from what is below it: 1.5rem on a page with no chat yet, 0.25rem in a
   *  chat or a project. */
  composerTop?: ReactNode;
  /** In the composer's column, above the composer and its spacers. */
  composerHeader?: ReactNode;
  composer: ReactNode;
  composerHidden?: boolean;
  /** Space above the composer (the search page). */
  composerTopSpace?: boolean;
  jumpToLatest?: JumpToLatest;
  bottom?: ReactNode;
}

/**
 * The page frame of a chat: the transcript, the composer row over its end,
 * the jump to the latest message and the space below. `/app` and a shared
 * chat both render it, so the composer and the jump button land in the same
 * place. The composer row publishes its height as `--app-composer-height`.
 *
 * A change of layout takes effect at once, and the composer glides from its
 * old place to its new one, with what is below it. The grid's rows cannot
 * make this motion: `auto` and `1fr` do not interpolate, and onboarding is
 * not a grid.
 */
export default function ChatShell({
  inChat,
  wide = false,
  rows = "chat",
  onboarding,
  transcript,
  top,
  ingress,
  composerTop,
  composerHeader,
  composer,
  composerHidden = false,
  composerTopSpace = false,
  jumpToLatest,
  bottom,
}: ChatShellProps) {
  const t = useTranslations("chat.app");
  const { hasBackground } = useAppBackground();
  // In a chat, the messages scroll under the composer row, so the scrollbar
  // spans the page. The row's height keeps the last message clear of it.
  const [composerRow, setComposerRow] = useState<HTMLDivElement | null>(null);
  usePublishedHeight(composerRow, "--app-composer-height");

  // A chat's first message can come while onboarding shows: the chat's
  // layout then takes over at once, and the steps leave inside the composer.
  const flexLayout = onboarding !== undefined && !inChat;
  const layout = flexLayout ? `onboarding-${onboarding}` : rows;

  const shellRef = useRef<HTMLDivElement | null>(null);
  const topRef = useRef<HTMLDivElement | null>(null);
  const bottomRef = useRef<HTMLDivElement | null>(null);
  // The input bar's lower edge: the point that glides. The row's own edges
  // also move when its content above or below the bar changes.
  const anchorRef = useRef<HTMLDivElement | null>(null);
  // Where the anchor is in the layout, from the shell's top. A size change
  // keeps it current, so a layout change finds the place it leaves.
  const anchorTop = useRef<number | null>(null);
  // The row over the bar, and where its lower edge is from the anchor. Its
  // distance from the bar differs by layout, so it glides on its own too.
  const topRowRef = useRef<HTMLDivElement | null>(null);
  const topRowEdge = useRef<number | null>(null);
  const glides = useRef<Animation[]>([]);
  const hasTopRow = !!composerTop;

  useLayoutEffect(() => {
    const shell = shellRef.current;
    const anchor = anchorRef.current;
    if (!shell || !composerRow || !anchor) return;

    const measure = () =>
      anchor.getBoundingClientRect().top -
      shell.getBoundingClientRect().top -
      translateY(composerRow);
    // Its content's edge: the row's own box ends at what is below it in
    // every layout, and the padding inside it is what differs.
    const measureTopRow = (topRow: HTMLElement) =>
      (topRow.firstElementChild ?? topRow).getBoundingClientRect().bottom -
      anchor.getBoundingClientRect().top -
      translateY(topRow);
    const glideFrom = (element: HTMLElement, distance: number) =>
      element.animate(
        [
          { transform: `translateY(${distance}px)` },
          { transform: "translateY(0)" },
        ],
        GLIDE
      );
    // Moves each part to its new place in the layout, and glides there from
    // where the part is drawn now, mid-glide or at rest.
    const settle = (glide: boolean) => {
      // The page is kept, hidden, while a shared chat shows. Nothing has a
      // place then: each part keeps its last one, and the page comes back
      // with no glide.
      if (shell.clientHeight === 0) return;
      const topRow = topRowRef.current;
      const previous = anchorTop.current;
      const previousEdge = topRowEdge.current;
      const offset = translateY(composerRow);
      const topRowOffset = topRow ? translateY(topRow) : 0;
      const next = measure();
      const nextEdge = topRow ? measureTopRow(topRow) : null;
      anchorTop.current = next;
      topRowEdge.current = nextEdge;
      if (!glide || previous === null || prefersReducedMotion()) return;
      if (typeof composerRow.animate !== "function") return;

      const distance = previous + offset - next;
      const topRowDistance =
        topRow && previousEdge !== null && nextEdge !== null
          ? previousEdge + topRowOffset - nextEdge
          : 0;
      if (Math.abs(distance) < 1 && Math.abs(topRowDistance) < 1) return;
      for (const running of glides.current) running.cancel();
      glides.current = [];
      if (Math.abs(distance) >= 1) {
        glides.current.push(glideFrom(composerRow, distance));
        if (bottomRef.current)
          glides.current.push(glideFrom(bottomRef.current, distance));
      }
      if (topRow && Math.abs(topRowDistance) >= 1)
        glides.current.push(glideFrom(topRow, topRowDistance));
    };
    settle(true);

    let shellHeight = shell.clientHeight;
    const observer = new ResizeObserver(() => {
      // A project's details load after the page shows them, and its files
      // come and go: the composer follows them. A window that changes size
      // moves the composer at once, as in every other layout.
      const sameShell = shell.clientHeight === shellHeight;
      shellHeight = shell.clientHeight;
      if (!sameShell) {
        for (const running of glides.current) running.cancel();
        glides.current = [];
      }
      settle(layout === "project" && sameShell);
    });
    observer.observe(shell);
    observer.observe(composerRow);
    if (topRef.current) observer.observe(topRef.current);
    return () => observer.disconnect();
    // The row over the bar can come after the layout, as when the greeting
    // waits for the onboarding decision: its place is read then.
  }, [layout, composerRow, hasTopRow]);

  return (
    <Section
      ref={shellRef}
      justifyContent="start"
      alignItems="stretch"
      height="auto"
      gap={0}
      className={cn(
        "flex-1 min-h-0",
        // The chat column's width, set once here: the messages, the
        // first-open skeleton, the greeting row and the composer all read it.
        // Both widths are lengths, so the switch animates instead of jumping.
        // The wide token includes the side gutter (1rem each side at md and
        // up); the reading width does not.
        wide
          ? "[--app-chat-column-width:calc(var(--width-chat-wide-max)_-_2rem)]"
          : "[--app-chat-column-width:var(--chat-reading-width)]",
        // Onboarding stays a flex column so the bottom spacer yields to tall
        // steps before the step card shrinks and scrolls.
        !flexLayout && cn("grid grid-cols-[minmax(0,1fr)]", ROWS_CLASS[rows])
      )}
    >
      <Section
        justifyContent="start"
        height="auto"
        gap={0}
        className={cn(
          // Only its content takes the pointer: with no chat, the cell lies
          // over the page.
          "row-start-1 -row-end-1 col-start-1 min-h-0 overflow-hidden relative pointer-events-none *:pointer-events-auto *:data-[presence-phase=leaving]:absolute *:data-[presence-phase=leaving]:inset-0",
          flexLayout && "hidden"
        )}
      >
        {transcript}
      </Section>

      <Section
        ref={topRef}
        justifyContent="start"
        height="auto"
        gap={0}
        className={cn(
          // As the chat's cell: in a chat this cell is empty, and it lies
          // over the messages.
          "row-start-1 col-start-1 min-h-0 overflow-hidden relative pointer-events-none *:pointer-events-auto *:data-[presence-phase=leaving]:absolute *:data-[presence-phase=leaving]:inset-0",
          flexLayout && "grow shrink-0 basis-auto"
        )}
      >
        {top}
      </Section>

      <Section
        ref={setComposerRow}
        data-testid="app-composer-row"
        justifyContent="start"
        height="auto"
        gap={0}
        className={cn(
          "row-start-2 col-start-1",
          SIDE_GUTTER,
          // Over the chat's scroll area, which keeps its scrollbar
          inChat && "relative z-10 pointer-events-none",
          flexLayout && "grow-0 shrink basis-auto min-h-0",
          composerHidden && "hidden"
        )}
      >
        <Section
          justifyContent="start"
          alignItems="stretch"
          height="auto"
          gap={0}
          className={cn(
            "relative pointer-events-auto",
            inChat && (hasBackground ? "backdrop-blur-md" : "bg-background"),
            flexLayout && "min-h-0",
            CHAT_COLUMN_WIDTH
          )}
        >
          {ingress}
          {composerTop && (
            <div
              ref={topRowRef}
              className={cn(
                flexLayout
                  ? // It keeps its height, and tall steps scroll below it.
                    "shrink-0 pb-6"
                  : rows === "welcome"
                    ? // Out of the flow: the bar, not the row with it, is in
                      // the middle of the page.
                      "absolute bottom-full inset-x-0 pb-6"
                    : "pb-1"
              )}
            >
              {composerTop}
            </div>
          )}
          <div className="absolute -top-11 self-center">
            <Presence show={!!jumpToLatest?.show} width="fit">
              <Button
                icon={SvgChevronDown}
                onClick={jumpToLatest?.onClick}
                aria-label={
                  jumpToLatest?.reason
                    ? undefined
                    : t("scrollToBottomButton.label")
                }
                prominence="secondary"
                size="sm"
                rounding="full"
              >
                {jumpToLatest?.reason}
              </Button>
            </Presence>
          </div>

          {composerHeader}

          <div className={cn(flexLayout && "shrink-0")}>
            {composerTopSpace && <div className="h-[14px]" />}
            {composer}
            <div ref={anchorRef} />
            {inChat && <div className="h-[14px]" />}
          </div>
        </Section>
      </Section>

      <Section
        ref={bottomRef}
        justifyContent="start"
        height="auto"
        gap={0}
        className={cn(
          "row-start-3 col-start-1 min-h-0",
          SIDE_GUTTER,
          flexLayout && onboarding
            ? cn("overflow-y-auto", ONBOARDING_BOTTOM_CLASS[onboarding])
            : "overflow-hidden"
        )}
      >
        {bottom}
      </Section>
    </Section>
  );
}

/** The transcript's end spacer: keeps the last message clear of the
 *  composer row. Pass it as the chat scroller's `footer`. */
export function ChatComposerSpacer() {
  return <div aria-hidden className="shrink-0 h-(--app-composer-height)" />;
}
