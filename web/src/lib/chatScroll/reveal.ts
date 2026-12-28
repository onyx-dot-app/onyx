import { FOLD_OPEN_MS } from "@opal/components";
import { prefersReducedMotion } from "@opal/utils";
import {
  footerHeight,
  TURN_TOP_OFFSET_PX,
} from "@/lib/chatScroll/scrollGeometry";

const REVEAL_EASE_SHARE = 0.1;
const REVEAL_EASE_MAX_MS = 1500;

/** Follow the opening fold until it fits or its top reaches the viewport. */
export function revealRow(
  view: HTMLElement,
  content: HTMLElement,
  row: Element,
  move: (delta: number) => void,
  finish: (fits: boolean) => void
) {
  const start = performance.now();
  const reduced = prefersReducedMotion();
  let frame: number;
  const step = (now: number) => {
    if (!row.isConnected || row.closest("[inert]")) {
      finish(true);
      return;
    }
    const viewport = view.getBoundingClientRect();
    const rect = row.getBoundingClientRect();
    const hidden = rect.bottom - viewport.bottom + footerHeight(content);
    const room = rect.top - viewport.top - TURN_TOP_OFFSET_PX;
    const delta = Math.min(hidden, room);
    const elapsed = now - start;
    if (delta > 0.5 && elapsed < REVEAL_EASE_MAX_MS) {
      // A minimum pixel prevents rounding from stalling the animation.
      move(
        reduced
          ? delta
          : Math.min(delta, Math.max(1, delta * REVEAL_EASE_SHARE))
      );
    } else if (elapsed >= FOLD_OPEN_MS) {
      finish(hidden <= 0.5);
      return;
    }
    if (reduced) finish(hidden <= 0.5);
    else frame = requestAnimationFrame(step);
  };
  if (reduced) step(start);
  else frame = requestAnimationFrame(step);
  return () => cancelAnimationFrame(frame);
}
