"use client";

import { IconLoader } from "@opal/loaders/icon-loader/components";

// ---------------------------------------------------------------------------
// InputLoader
// ---------------------------------------------------------------------------

/**
 * The spinner an Opal input shows while its `loading` prop is set: work
 * behind the input is running, such as its own save. Every input shows the
 * same one; the input stays usable and keeps its normal look.
 */
function InputLoader() {
  return <IconLoader className="text-text-03" />;
}

export { InputLoader };
