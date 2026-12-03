"use client";

import { useEffect, useEffectEvent, type RefObject } from "react";

type ListenerTarget = Window | Document | HTMLElement | null | undefined;

/**
 * Listens for a DOM event while the component is mounted.
 *
 * The handler can change on each render without re-adding the listener.
 * `target` is `window`, `document`, an element, or a ref to one; `null`
 * pauses the listener, so a caller can turn it off with `enabled && window`.
 *
 * @example
 * ```tsx
 * useEventListener(open && document, "keydown", (event) => {
 *   if (event.key === "Escape") close();
 * });
 * useEventListener(window, "resize", measure, { passive: true });
 * ```
 */
export default function useEventListener<K extends keyof WindowEventMap>(
  target: Window | null | undefined | false,
  type: K,
  handler: (event: WindowEventMap[K]) => void,
  options?: AddEventListenerOptions
): void;
export default function useEventListener<K extends keyof DocumentEventMap>(
  target: Document | null | undefined | false,
  type: K,
  handler: (event: DocumentEventMap[K]) => void,
  options?: AddEventListenerOptions
): void;
export default function useEventListener<
  K extends keyof HTMLElementEventMap,
  T extends HTMLElement = HTMLElement,
>(
  target: T | RefObject<T | null> | null | undefined | false,
  type: K,
  handler: (event: HTMLElementEventMap[K]) => void,
  options?: AddEventListenerOptions
): void;
export default function useEventListener(
  target: ListenerTarget | RefObject<HTMLElement | null> | false,
  type: string,
  handler: (event: Event) => void,
  options?: AddEventListenerOptions
): void {
  const onEvent = useEffectEvent(handler);
  const capture = options?.capture ?? false;
  const passive = options?.passive;
  const once = options?.once ?? false;
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- the shared DOM listener: adds it to the target and removes it on cleanup
  useEffect(() => {
    // A ref target is read here, after its element mounts.
    const element: ListenerTarget =
      target && "current" in target ? target.current : target || null;
    if (!element) return;
    const listener = (event: Event) => onEvent(event);
    element.addEventListener(type, listener, { capture, passive, once });
    return () => element.removeEventListener(type, listener, { capture });
  }, [target, type, capture, passive, once]);
}
