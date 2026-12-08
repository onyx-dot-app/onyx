"use client";

import { useCallback, useState } from "react";
import { useResizeObserver } from "@opal/hooks";

/**
 * Whether an element is laid out, false while its own `display` is `none`, such as a panel a container query hides.
 * Pass the returned callback as the element's ref. Shown until measured.
 */
export default function useIsDisplayed<T extends HTMLElement>(): [
  (node: T | null) => void,
  boolean,
] {
  const [node, setNode] = useState<T | null>(null);
  const [displayed, setDisplayed] = useState(true);
  // Measure on attach, so the first paint after mount is already right.
  const ref = useCallback((element: T | null) => {
    setNode(element);
    if (element) setDisplayed(getComputedStyle(element).display !== "none");
  }, []);
  // Turning `display: none` on or off resizes the box, so a query flipping it is caught here.
  useResizeObserver(node, () => {
    if (node) setDisplayed(getComputedStyle(node).display !== "none");
  });
  return [ref, displayed];
}
