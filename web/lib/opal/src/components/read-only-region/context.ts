import { createContext, useContext } from "react";

// True inside a readable `ReadOnlyRegion` that is read-only.
export const ReadableRegionContext = createContext(false);

/**
 * Whether this element is inside a readable read-only region. The region
 * disables native form controls; a control that only helps reading, such as
 * a tab, renders as a non-form element there so it keeps working.
 */
export function useInReadableRegion(): boolean {
  return useContext(ReadableRegionContext);
}
