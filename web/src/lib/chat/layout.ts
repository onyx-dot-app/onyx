import type { Message } from "@/app/app/types";
import { cn } from "@opal/utils";

const CHAT_COLUMN_MAX_WIDTH =
  "max-w-[var(--app-chat-column-width,var(--chat-reading-width))]";

/** Animates a transcript width change; every surface it widens uses this. */
export const CHAT_WIDTH_TRANSITION =
  "transition-[max-width] duration-300 ease-in-out motion-reduce:transition-none";

/** The reading-width cap on a conversation's rows. */
export const CHAT_COLUMN_WIDTH = cn(
  CHAT_COLUMN_MAX_WIDTH,
  CHAT_WIDTH_TRANSITION
);

/** A conversation row: full width, centred, capped at the column width. */
export const CHAT_COLUMN_ROW = cn("w-full self-center", CHAT_COLUMN_WIDTH);

/** The side gutter around a conversation; it matches the input bar's. */
export const CHAT_GUTTER = "px-2 sm:px-4";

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

/** Hides a message's footer row until the message (a `group/message`) is
 * hovered for 100ms. After the pointer leaves, the row stays for 300ms and
 * then fades out, so a short exit does not hide it. Open menus, keyboard
 * focus anywhere in the message (with no delay) and touch screens keep it
 * shown. The focus rule is written out: `group-has-[:focus-visible]` makes
 * a selector for which each focus change computes the style of the whole
 * page again. */
export const MESSAGE_FOOTER_REVEAL =
  "opacity-0 transition-opacity delay-300 duration-200 ease-out group-hover/message:opacity-100 group-hover/message:delay-100 group-hover/message:duration-150 [[class~='group/message']:has(:focus-visible)_&]:opacity-100 [[class~='group/message']:has(:focus-visible)_&]:delay-0 has-[[aria-expanded=true]]:opacity-100 no-hover:opacity-100";

/** Messages sit 4rem apart, within a turn and between turns: each message's
 * toolbar band (2rem, `MESSAGE_ACTION_SIZING`) plus the 2rem gap after it. A
 * message without a toolbar keeps an empty band of the same height. */
export const MESSAGE_TOOLBAR_SLOT = "h-8 shrink-0";

/** Both message toolbars: a 2rem band (`MESSAGE_TOOLBAR_SLOT`) of 22px
 * controls with a 14px glyph, between Opal's xs and sm presets. */
export const MESSAGE_ACTION_SIZING =
  "chat-message-actions h-8 shrink-0 [&_button]:h-[1.375rem] [&_button]:min-w-[1.375rem] [&_button_svg]:max-h-3.5 [&_button_svg]:max-w-3.5";
