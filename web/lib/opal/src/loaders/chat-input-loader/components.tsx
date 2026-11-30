"use client";

import "@opal/loaders/styles.css";
import { useOpalStrings } from "@opal/strings";

/**
 * A chat input that has not loaded: one shimmering block with the input
 * bar's resting height and rounding. Fills its column.
 */
function ChatInputLoader() {
  const strings = useOpalStrings();
  return (
    <div
      role="status"
      aria-label={strings.loading}
      className="opal-shimmer-block h-22 w-full rounded-16"
    />
  );
}

export { ChatInputLoader };
