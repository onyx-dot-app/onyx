"use client";

import "@opal/loaders/styles.css";
import { useOpalStrings } from "@opal/strings";

interface BlockLoaderProps {
  /** What is loading, for screen readers. @default the Opal loading label */
  label?: string;
}

/**
 * Content of unknown shape that has not loaded, such as a drawing: one
 * shimmering block, 120px tall, with a card's rounding. Fills its column.
 */
function BlockLoader({ label }: BlockLoaderProps) {
  const strings = useOpalStrings();
  return (
    <div
      role="status"
      aria-busy
      aria-label={label ?? strings.loading}
      className="opal-shimmer-block h-30 w-full rounded-12"
    />
  );
}

export { BlockLoader, type BlockLoaderProps };
