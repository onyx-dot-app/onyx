import { cn } from "@opal/utils";

const CHAT_COLUMN_MAX_WIDTH =
  "md:max-w-[var(--app-chat-column-width,var(--width-chat-message-max))]";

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
