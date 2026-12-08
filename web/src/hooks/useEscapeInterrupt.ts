import { type RefObject, useRef } from "react";
import { useEventListener, useIsClient } from "@opal/hooks";

interface UseEscapeInterruptArgs {
  /** Only listen while true (e.g. a response is streaming). */
  enabled: boolean;
  /** Fired on an unhandled Esc. */
  onInterrupt: () => void;
  /** Only for an Esc pressed inside this element, such as a side panel. */
  within?: RefObject<HTMLElement | null>;
}

const ESCAPE_RESERVED_LAYER_SELECTOR = [
  '[role="dialog"]',
  '[role="alertdialog"]',
  '[role="menu"]',
  '[role="listbox"]',
].join(",");

function isVisibleElement(element: Element): boolean {
  if (!(element instanceof HTMLElement)) return false;
  if (element.hidden || element.getAttribute("aria-hidden") === "true") {
    return false;
  }
  if (element.getClientRects().length === 0) return false;

  const style = window.getComputedStyle(element);
  return style.display !== "none" && style.visibility !== "hidden";
}

/** Whether a visible dialog, menu or listbox takes Escape first. */
export function hasVisibleEscapeReservedLayer(): boolean {
  return Array.from(
    document.querySelectorAll(ESCAPE_RESERVED_LAYER_SELECTOR)
  ).some(isVisibleElement);
}

/**
 * Single-Esc interrupt. A window-level listener catches Escape whether or not
 * the input has focus, while still letting dialogs, menus, listboxes, and
 * handlers that already consumed Escape take precedence.
 */
export function useEscapeInterrupt({
  enabled,
  onInterrupt,
  within,
}: UseEscapeInterruptArgs): void {
  const isClient = useIsClient();
  const target = isClient && enabled ? window : null;
  // Escape events that arrived while a dialog, menu or listbox was visible.
  const reservedLayerEvents = useRef(new WeakSet<KeyboardEvent>());

  useEventListener(
    target,
    "keydown",
    (event) => {
      if (event.key !== "Escape") return;
      if (hasVisibleEscapeReservedLayer()) {
        reservedLayerEvents.current.add(event);
      }
    },
    { capture: true }
  );

  useEventListener(target, "keydown", (event) => {
    if (event.key !== "Escape") return;
    // Holding Esc should only interrupt once.
    if (event.repeat) return;
    // A popover/dialog already handled Esc (e.g. closed a menu) — leave it alone.
    if (event.defaultPrevented || event.isComposing) return;
    if (
      reservedLayerEvents.current.has(event) ||
      hasVisibleEscapeReservedLayer()
    ) {
      return;
    }
    if (
      within &&
      !(event.target instanceof Node && within.current?.contains(event.target))
    ) {
      return;
    }

    event.preventDefault();
    onInterrupt();
  });
}
