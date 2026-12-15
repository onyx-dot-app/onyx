"use client";

import { useState, type ReactNode } from "react";
import { useTranslations } from "next-intl";
import { Button, Presence } from "@opal/components";
import { SvgChevronDown } from "@opal/icons";
import { usePublishedHeight } from "@opal/hooks";
import { Section } from "@opal/layouts";
import { cn } from "@opal/utils";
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
  /** The page shows a chat: the top cell spans the composer's row, so the
   *  transcript scrolls under the composer. */
  inChat: boolean;
  /** The wide chat column. */
  wide?: boolean;
  /** The grid's rows. Ignored while onboarding lays out the page. */
  rows?: ChatShellRows;
  /** Onboarding lays the cells out as a flex column, for the chat or the
   *  search composer. */
  onboarding?: keyof typeof ONBOARDING_BOTTOM_CLASS;
  /** The transcript, or the page above the composer. */
  top: ReactNode;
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
 */
export default function ChatShell({
  inChat,
  wide = false,
  rows = "chat",
  onboarding,
  top,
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

  return (
    <Section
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
        !onboarding &&
          cn(
            "grid grid-cols-[minmax(0,1fr)] transition-[grid-template-rows] duration-150 ease-in-out",
            ROWS_CLASS[rows]
          )
      )}
    >
      <Section
        justifyContent="start"
        height="auto"
        gap={0}
        className={cn(
          "row-start-1 col-start-1 min-h-0 overflow-hidden relative *:data-[presence-phase=leaving]:absolute *:data-[presence-phase=leaving]:inset-0",
          inChat && "row-end-3",
          onboarding && "grow shrink-0 basis-auto"
        )}
      >
        {top}
      </Section>

      <Section
        ref={setComposerRow}
        data-testid="app-composer-row"
        data-activity-room
        justifyContent="start"
        height="auto"
        gap={0}
        className={cn(
          "row-start-2 col-start-1",
          SIDE_GUTTER,
          // Over the chat's scroll area, which keeps its scrollbar
          inChat && "relative z-10 pointer-events-none",
          onboarding && "grow-0 shrink basis-auto min-h-0",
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
            onboarding && "min-h-0",
            CHAT_COLUMN_WIDTH
          )}
        >
          {inChat && !hasBackground && (
            <div className="absolute bottom-full inset-x-0 h-6 bg-linear-to-t from-background to-transparent pointer-events-none" />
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

          <div className={cn(onboarding && "shrink-0")}>
            <div
              className={cn(
                "transition-all duration-150 ease-in-out overflow-hidden",
                composerTopSpace ? "h-[14px]" : "h-0"
              )}
            />
            {composer}
            <div
              className={cn(
                "transition-all duration-150 ease-in-out overflow-hidden",
                inChat ? "h-[14px]" : "h-0"
              )}
            />
          </div>
        </Section>
      </Section>

      <Section
        justifyContent="start"
        height="auto"
        gap={0}
        className={cn(
          "row-start-3 min-h-0",
          SIDE_GUTTER,
          onboarding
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
