"use client";

import {
  useEffect,
  type ClipboardEvent as ReactClipboardEvent,
  type KeyboardEvent as ReactKeyboardEvent,
  type RefObject,
} from "react";
import { isTypingTarget } from "@opal/hooks";

const OPEN_LAYER_SELECTOR =
  '[role="dialog"], [role="alertdialog"], [role="menu"], [role="listbox"]';

const SPACE_ACTIVATES_SELECTOR =
  'button, a[href], summary, [role="button"], [role="link"], [role="checkbox"], [role="radio"], [role="switch"], [role="tab"], [role="option"], [role="menuitem"]';

function belongsToPage(target: EventTarget | null): boolean {
  if (isTypingTarget(target)) return false;
  return document.querySelector(OPEN_LAYER_SELECTOR) === null;
}

/** Whether Escape should stop the running response: no layer (dialog, menu,
 *  list) is open to take it, no handler took it, and it was not pressed in a
 *  field other than the composer. */
export function shouldStopOnEscape(
  event: KeyboardEvent,
  composer: HTMLElement | null
): boolean {
  if (event.key !== "Escape" || event.defaultPrevented || event.isComposing) {
    return false;
  }
  if (document.querySelector(OPEN_LAYER_SELECTOR) !== null) return false;
  const target = event.target;
  if (target instanceof Node && composer?.contains(target)) return true;
  return !isTypingTarget(target);
}

/** Whether a key press outside any field should type into the chat input. */
export function shouldTypeIntoComposer(event: KeyboardEvent): boolean {
  if (event.defaultPrevented || event.isComposing) return false;
  if (event.ctrlKey || event.metaKey || event.altKey) return false;
  if (event.key.length !== 1) return false;
  if (
    event.key === " " &&
    event.target instanceof Element &&
    event.target.closest(SPACE_ACTIVATES_SELECTOR) !== null
  ) {
    return false;
  }
  return belongsToPage(event.target);
}

export interface TypeToFocusTarget {
  focus: () => void;
  paste: (data: DataTransfer) => void;
  recall: (direction: "previous" | "next") => void;
}

/** Whether Up or Down pressed on the page itself, with nothing focused in
 *  it, should step the composer's history. A focused control (a tab list, a
 *  radio group) keeps its own arrows. */
export function shouldRecallIntoComposer(
  event: ReactKeyboardEvent<HTMLElement>
): boolean {
  if (event.key !== "ArrowUp" && event.key !== "ArrowDown") return false;
  if (event.defaultPrevented || event.nativeEvent.isComposing) return false;
  if (event.shiftKey || event.ctrlKey || event.metaKey || event.altKey) {
    return false;
  }
  if (event.target !== event.currentTarget) return false;
  return belongsToPage(event.target);
}

export interface TypeToFocusHandlers {
  onKeyDown: (event: ReactKeyboardEvent<HTMLElement>) => void;
  onPaste: (event: ReactClipboardEvent<HTMLElement>) => void;
}

/**
 * Event props for the chat page's focusable root. Typing and pasting that
 * land inside the page but outside any field go to the chat input. A key
 * press only moves focus, so the browser types the character there. Up and
 * Down on the page itself step the composer's history.
 */
export function typeToFocusHandlers(
  composerRef: RefObject<TypeToFocusTarget | null>
): TypeToFocusHandlers {
  return {
    onKeyDown: (event) => {
      if (shouldRecallIntoComposer(event)) {
        event.preventDefault();
        composerRef.current?.recall(
          event.key === "ArrowUp" ? "previous" : "next"
        );
        return;
      }
      if (shouldTypeIntoComposer(event.nativeEvent)) {
        composerRef.current?.focus();
      }
    },
    onPaste: (event) => {
      const composer = composerRef.current;
      if (!composer || event.defaultPrevented) return;
      if (!belongsToPage(event.target)) return;
      event.preventDefault();
      composer.paste(event.clipboardData);
    },
  };
}

/** Marks the chat page's root, whose own handlers take the keys inside it. */
export const TYPE_TO_FOCUS_PAGE_PROPS = { "data-type-to-focus-page": "" };

function insidePage(target: EventTarget | null): boolean {
  return (
    target instanceof Element &&
    target.closest("[data-type-to-focus-page]") !== null
  );
}

/**
 * Typing and pasting outside the chat page also go to the chat input: with
 * focus on a sidebar tab after a click on it, or on nothing at all. The same
 * rules apply as inside the page. With no chat input on the page, `composerRef`
 * is empty and the keys stay where they are.
 */
export function useTypeToFocusOutsidePage(
  composerRef: RefObject<TypeToFocusTarget | null>,
  enabled: boolean
): void {
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- listens for keydown and paste on the document to send typing outside the chat page to the chat input
  useEffect(() => {
    if (!enabled) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (insidePage(event.target)) return;
      if (shouldTypeIntoComposer(event)) composerRef.current?.focus();
    };
    const onPaste = (event: ClipboardEvent) => {
      const composer = composerRef.current;
      if (!composer || event.defaultPrevented || !event.clipboardData) return;
      if (insidePage(event.target) || !belongsToPage(event.target)) return;
      event.preventDefault();
      composer.paste(event.clipboardData);
    };
    document.addEventListener("keydown", onKeyDown);
    document.addEventListener("paste", onPaste);
    return () => {
      document.removeEventListener("keydown", onKeyDown);
      document.removeEventListener("paste", onPaste);
    };
  }, [composerRef, enabled]);
}
