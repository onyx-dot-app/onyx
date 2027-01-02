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

/**
 * A message is a body and a toolbar. The body is what the message shows
 * above its toolbar: the answer, a notice card, the user's bubble. The body
 * of one message ends 4rem above the body of the next, within a turn and
 * between turns:
 *
 *   0.5rem    `MESSAGE_TOOLBAR_LEAD`, between the body and its toolbar
 *   1.75rem   the toolbar, by the height of its buttons
 *   1.75rem   `MESSAGE_GAP`, the space after it
 *
 * The toolbar is in the flow and keeps its room whether it shows or not. A
 * message with no toolbar that another message follows keeps
 * `MESSAGE_TOOLBAR_SLOT`. The agents' answers inside a turn do not follow
 * this rule yet.
 */
export const MESSAGE_GAP = 7;

/** `MESSAGE_GAP` as a class, where the rows are not in a `Section`. */
export const MESSAGE_GAP_CLASS = "gap-7";

/** Takes back one `MESSAGE_GAP` after a row that shows nothing. */
export const MESSAGE_GAP_UNDO_CLASS = "-mb-7";

/** The room of a toolbar that is not drawn: the lead and the toolbar. */
export const MESSAGE_TOOLBAR_SLOT = "h-9 shrink-0";

/** The gap of the column that holds a message's body and its toolbar. */
export const MESSAGE_TOOLBAR_LEAD = 2;

/**
 * The content rail. The first thing a message draws on a line, a letter or
 * the glyph of an icon, is 0.875rem from the message's edge. That is where
 * the first icon of the composer is.
 *
 * A component keeps room around what it draws, so each kind of item has its
 * own inset to land on the rail:
 *
 *   text     0.75rem   `Text` keeps 0.125rem around its letters
 *   control  0.5rem    an md button keeps 0.375rem around its icon
 *
 * Text in a row of controls adds the difference, 0.25rem. Each inset is
 * padding, in logical classes. A bordered card sits at the edge.
 *
 * The rail is at the start of a message. A row of controls at the end, the
 * toolbar of the user's message, has no inset: its last button ends at the
 * message's edge.
 */
export const MESSAGE_INSET = {
  text: "px-3",
  control: { start: "w-fit ps-2", end: "w-fit" },
  textInControl: "px-1",
} as const;

/** Both message toolbars: a row of Opal's md controls, as tall as they are.
 * The minimum holds the row open when it has only the time. */
export const MESSAGE_ACTION_SIZING = "chat-message-actions min-h-7 shrink-0";
