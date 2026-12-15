"use client";

import "@opal/loaders/styles.css";
import { useOpalStrings } from "@opal/strings";
import { cn } from "@opal/utils";

interface ChatInputLoaderProps {
  /** Include the controls row below the text row, as the chat input has at
   *  rest. Without it, the block is one row tall, as the search input. @default true */
  controls?: boolean;
}

/**
 * A chat input that has not loaded: one shimmering block with the input
 * bar's resting height and rounding. Fills its column.
 */
function ChatInputLoader({ controls = true }: ChatInputLoaderProps) {
  const strings = useOpalStrings();
  return (
    <div
      role="status"
      aria-label={strings.loading}
      className={cn(
        "opal-shimmer-block w-full rounded-16",
        controls ? "h-22" : "h-11"
      )}
    />
  );
}

export { ChatInputLoader, type ChatInputLoaderProps };
