import type { Message } from "@/app/app/types";
import { cn } from "@opal/utils";

const CHAT_COLUMN_MAX_WIDTH =
  "max-w-[var(--app-chat-column-width,var(--chat-reading-width))]";

/** Animates a transcript width change; every surface it widens uses this. */
export const CHAT_WIDTH_TRANSITION =
  "transition-[max-width,margin-inline-start] duration-300 ease-in-out motion-reduce:transition-none";

/** Centres the column on an even whole pixel (`globals.css`). */
export const CHAT_COLUMN_SNAP = "chat-column-snap";

/** The reading-width cap on a conversation's rows. */
export const CHAT_COLUMN_WIDTH = cn(
  CHAT_COLUMN_MAX_WIDTH,
  CHAT_COLUMN_SNAP,
  CHAT_WIDTH_TRANSITION
);

/** A conversation row: full width, centred, capped at the column width. */
export const CHAT_COLUMN_ROW = cn("w-full self-center", CHAT_COLUMN_WIDTH);

/** The scrollbar gutter a chat's scroll view has at its left and its right,
 * which `ChatScrollContainer` measures. Zero with overlay scrollbars. */
export const CHAT_SCROLLBAR_LEFT_VAR = "--chat-scrollbar-left";
export const CHAT_SCROLLBAR_RIGHT_VAR = "--chat-scrollbar-right";

/** The side gutter around a conversation. With the scroll view's own
 * scrollbar gutter it equals the input bar's, so a column narrower than its
 * cap ends on the input card's edges. */
export const CHAT_GUTTER =
  "px-2 sm:pl-[max(0px,calc(1rem-var(--chat-scrollbar-left,0px)))] sm:pr-[max(0px,calc(1rem-var(--chat-scrollbar-right,0px)))]";

interface ChatTurn {
  first: Message;
  startIndex: number;
  rows: Message[];
}

/** A page of older history may start with a reply to a question on the preceding page. */
export function groupChatTurns(messages: readonly Message[]): ChatTurn[] {
  const turns: ChatTurn[] = [];
  for (const [index, message] of messages.entries()) {
    const turn = turns.at(-1);
    if (!turn || message.type === "user") {
      turns.push({ first: message, startIndex: index, rows: [message] });
    } else {
      turn.rows.push(message);
    }
  }
  return turns;
}

/** The end of one message is 2rem above the start of the next, within a turn
 * and between turns. A message ends with its toolbar band: the lead above
 * the toolbar (`MESSAGE_TOOLBAR_LEAD`) and the 2rem toolbar
 * (`MESSAGE_ACTION_SIZING`). The band takes its room whether the toolbar
 * shows or not, and nothing is drawn outside it: no margin and no translate.
 * A reply without a toolbar keeps an empty band of the same height. */
export const MESSAGE_TOOLBAR_SLOT = "h-[2.625rem] shrink-0";

/** The room between a message's content and its toolbar, and the toolbar's
 * inset from the message's edge, by side: a reply or a notice (start), the
 * user's message (end). Padding, in logical classes. The fill of the user's
 * bubble makes the space under it look smaller than under a reply's bare
 * text, so its lead is not zero. */
export const MESSAGE_TOOLBAR_LEAD = {
  start: "ps-2 pt-2.5",
  end: "pe-2 pt-1",
} as const;

/** Both message toolbars: 2rem of Opal's md controls. */
export const MESSAGE_ACTION_SIZING = "chat-message-actions h-8 shrink-0";
