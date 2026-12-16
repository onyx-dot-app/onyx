import { smoothScroll } from "@opal/utils";
import { revealRow } from "@/lib/chatScroll/reveal";
import {
  atEnd,
  measure,
  observeChatLayout,
  showJumpButton,
  TURN_TOP_OFFSET_PX,
} from "@/lib/chatScroll/scrollGeometry";
import { listenForScrollInput } from "@/lib/chatScroll/scrollInput";
import { findTopRow, getChatScrollMemory } from "@/lib/chatScroll/scrollMemory";

interface Options {
  autoScroll: boolean;
  pauseFollowing: boolean;
  isStreaming: boolean;
  anchorSelector?: string;
  onScrollButtonVisibilityChange?: (visible: boolean) => void;
}

type Mode = "following" | "reading" | "gliding";

/** One owner per mounted chat. Layout can maintain following, never start it. */
export function createScrollController(
  view: HTMLElement,
  content: HTMLElement,
  sessionId?: string
) {
  const memory = sessionId ? getChatScrollMemory(sessionId) : undefined;
  let options: Options = {
    autoScroll: true,
    pauseFollowing: false,
    isStreaming: false,
  };
  let placed = false;
  let mode: Mode = "following";
  let previous = measure(view);
  let width = view.clientWidth;
  const pendingAnchors = new Map<HTMLElement, number>();
  let glide: AbortController | undefined;
  let reveal: { cancel?: () => void } | undefined;
  let frame: number | undefined;
  let visible: boolean | undefined;

  function publish() {
    const show = showJumpButton(view, content, layout.latestTurn());
    if (visible !== show) {
      visible = show;
      options.onScrollButtonVisibilityChange?.(show);
    }
    if (!memory || !placed || mode === "gliding") return;
    if (mode === "following") {
      memory.position = { kind: "end" };
    } else {
      const row = findTopRow(view);
      memory.position = row ? { kind: "row", ...row } : null;
    }
  }

  function move(top: number) {
    view.scrollTo({ top, behavior: "instant" });
    previous = measure(view);
  }

  // Every automatic correction, including a deferred resize, passes here.
  function reconcile({ completedJump = false, anchorDelta = 0 } = {}) {
    const position = measure(view);
    const resized = width !== view.clientWidth;
    // Growth below a reader changes the distance to the end without a
    // scroll event. Keep the baseline current for their next gesture.
    if (position.top === previous.top) previous = position;
    const scrolling = input.active();
    if (pendingAnchors.size && (!scrolling || !options.autoScroll)) {
      // The reader may have passed a resized row before the gesture ended.
      // Only measure rows at settlement, never on each step of a fling.
      const viewportTop = scrolling ? null : view.getBoundingClientRect().top;
      for (const [row, delta] of pendingAnchors) {
        if (
          viewportTop === null ||
          (content.contains(row) &&
            row.getBoundingClientRect().bottom <= viewportTop)
        ) {
          anchorDelta += delta;
        }
      }
    }
    const anchoredTop = Math.max(
      0,
      Math.min(position.end, position.top + anchorDelta)
    );
    const needsFollow =
      mode === "following" && !reveal && position.end - anchoredTop >= 1;
    // An explicit jump includes growth during its glide. The user's
    // auto-scroll preference applies to subsequent growth.
    const followEnabled = completedJump || options.autoScroll || resized;
    if (needsFollow && !followEnabled) mode = "reading";
    if (!scrolling) {
      width = view.clientWidth;
      pendingAnchors.clear();
      const target =
        needsFollow &&
        followEnabled &&
        (completedJump || !options.pauseFollowing)
          ? position.end
          : anchoredTop;
      if (target !== position.top) move(target);
    }
    publish();
  }

  function schedule() {
    if (frame !== undefined) return;
    frame = requestAnimationFrame(() => {
      frame = undefined;
      reconcile();
    });
  }

  function cancelMotion() {
    if (glide) {
      glide.abort();
      glide = undefined;
      previous = measure(view);
      mode = atEnd(previous) ? "following" : "reading";
    }
    reveal?.cancel?.();
    reveal = undefined;
  }

  const input = listenForScrollInput(view, cancelMotion, onScroll, () => {
    // The compositor can move before the main thread receives scroll.
    recordPosition(true);
    reconcile();
  });
  const layout = observeChatLayout(view, content, schedule);

  function recordPosition(user: boolean) {
    const position = measure(view);
    const delta = position.top - previous.top;
    // Anchoring moves the end by the same amount. A shrink can also clamp
    // a reader to the end without any user movement.
    const anchored =
      position.end !== previous.end &&
      Math.abs(position.gap - previous.gap) < 1;
    // A reflow can grow rows above and shrink rows below a held pointer.
    // Reaching a moving boundary alone does not show a drag to the end.
    const clamped =
      atEnd(position) &&
      (position.end < previous.top ||
        (input.held && position.end !== previous.end));
    previous = position;
    if (user && delta !== 0 && !anchored && !clamped && !reveal && !glide) {
      mode = atEnd(position) ? "following" : "reading";
    }
    return delta !== 0;
  }

  function onScroll() {
    const active = input.active();
    if (recordPosition(active) && active) input.moved();
    schedule();
  }

  function update(next: Options) {
    const resumed =
      next.autoScroll &&
      !next.pauseFollowing &&
      (!options.autoScroll || options.pauseFollowing);
    const callbackChanged =
      next.onScrollButtonVisibilityChange !==
      options.onScrollButtonVisibilityChange;
    options = next;
    if (callbackChanged) visible = undefined;
    if (!placed && next.anchorSelector) {
      placed = true;
      const saved = memory?.position;
      const row =
        saved?.kind === "row"
          ? view.querySelector<HTMLElement>(`#${CSS.escape(saved.rowId)}`)
          : null;
      if (row && saved?.kind === "row") {
        move(
          view.scrollTop +
            row.getBoundingClientRect().top -
            view.getBoundingClientRect().top -
            saved.rowOffset
        );
        mode = "reading";
      } else {
        move(measure(view).end);
      }
      publish();
    } else if (resumed) {
      reconcile();
    } else if (callbackChanged) {
      publish();
    }
  }

  function navigate(behavior: ScrollBehavior, selector?: string) {
    cancelMotion();
    input.reset();
    pendingAnchors.clear();
    const { end, top } = measure(view);
    const anchor = selector ? view.querySelector<HTMLElement>(selector) : null;
    const target = anchor
      ? Math.min(
          end,
          top +
            anchor.getBoundingClientRect().top -
            view.getBoundingClientRect().top -
            TURN_TOP_OFFSET_PX
        )
      : end;
    const destination = target >= end - 1 ? "following" : "reading";
    if (behavior !== "smooth" || Math.abs(target - top) < 1) {
      mode = destination;
      if (target !== top) move(target);
      else previous = measure(view);
      publish();
      return;
    }
    // Limit the number of windowed rows mounted along a long glide.
    if (target - top > 2 * view.clientHeight) move(target - view.clientHeight);
    mode = "gliding";
    glide = new AbortController();
    const { signal } = glide;
    void smoothScroll(view, { top: target }, { signal }).then(() => {
      if (signal.aborted) return;
      glide = undefined;
      mode = destination;
      previous = measure(view);
      reconcile({ completedJump: destination === "following" });
    });
  }

  function prepareReveal(row: Element) {
    if (
      mode === "gliding" ||
      (mode === "following" && options.autoScroll && options.isStreaming)
    )
      return;
    // Suspend following until the fold needs a move. Cancelling a fitting
    // fold then needs no mode restoration, even when another fold opens.
    cancelMotion();
    const current: typeof reveal = {};
    reveal = current;
    function finish(fits: boolean) {
      if (reveal !== current) return;
      reveal = undefined;
      if (!fits) mode = "reading";
      schedule();
    }
    return (cancelled = false) => {
      if (reveal !== current) return;
      if (cancelled) {
        current.cancel?.();
        finish(true);
        return;
      }
      current.cancel = revealRow(
        view,
        content,
        row,
        (delta) => {
          if (reveal !== current || input.held) return;
          mode = "reading";
          move(view.scrollTop + delta);
        },
        finish
      );
    };
  }

  return {
    update,
    prepareReveal,
    scrollToBottom: (behavior: ScrollBehavior = "smooth") => navigate(behavior),
    scrollToNewTurn: () => navigate("smooth", options.anchorSelector),
    adjustAnchor(row: HTMLElement, delta: number) {
      // A shrink at the end has already been clamped by the browser.
      if (glide || (delta < 0 && atEnd(measure(view)))) return;
      if (input.active()) {
        pendingAnchors.set(row, (pendingAnchors.get(row) ?? 0) + delta);
      } else {
        reconcile({ anchorDelta: delta });
      }
    },
    releaseFollowing() {
      cancelMotion();
      pendingAnchors.clear();
      mode = "reading";
    },
    dispose() {
      cancelMotion();
      input.dispose();
      layout.dispose();
      if (frame !== undefined) cancelAnimationFrame(frame);
    },
  };
}
