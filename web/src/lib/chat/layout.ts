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

/** The side gutter around a conversation; it matches the input bar's. */
export const CHAT_GUTTER = "px-2";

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

/** Messages sit 4rem apart, within a turn and between turns: each message's
 * toolbar band (2rem, `MESSAGE_ACTION_SIZING`) plus the 2rem gap after it. A
 * message without a toolbar keeps an empty band of the same height. */
export const MESSAGE_TOOLBAR_SLOT = "h-8 shrink-0";

/** Both message toolbars: a 2rem band (`MESSAGE_TOOLBAR_SLOT`) of Opal's
 * md controls. */
export const MESSAGE_ACTION_SIZING = "chat-message-actions h-8 shrink-0";
