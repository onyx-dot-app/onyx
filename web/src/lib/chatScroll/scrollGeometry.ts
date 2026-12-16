const BUTTON_THRESHOLD_PX = 32;
export const TURN_TOP_OFFSET_PX = 16;

export function measure(view: HTMLElement) {
  const end = Math.max(0, view.scrollHeight - view.clientHeight);
  // Safari can report positions outside the scroll range during overscroll.
  const top = Math.max(0, Math.min(end, view.scrollTop));
  return { top, end, gap: end - top };
}

// scrollTop is fractional, but the two heights are rounded.
export function atEnd(position: ReturnType<typeof measure>) {
  return position.gap < 1;
}

// A single observer delivers all rows in one layout before paint. Applying
// corrections per row would mix old and new coordinates within the batch.
export function observeRowHeights(
  onResize: (changes: Map<HTMLElement, number>) => void
) {
  const rows = new WeakMap<
    HTMLElement,
    { height: number; save: (height: number) => void }
  >();
  const observer = new ResizeObserver((entries) => {
    const changes = CSS.supports("overflow-anchor", "auto")
      ? null
      : new Map<HTMLElement, number>();
    for (const { target } of entries) {
      if (!(target instanceof HTMLElement)) continue;
      const row = rows.get(target);
      if (!row) continue;
      const height = target.offsetHeight;
      const delta = height - row.height;
      row.height = height;
      row.save(height);
      if (delta) changes?.set(target, delta);
    }
    if (changes?.size) onResize(changes);
  });
  return {
    observe(row: HTMLElement, save: (height: number) => void) {
      rows.set(row, { height: row.offsetHeight, save });
      observer.observe(row);
      return () => {
        observer.unobserve(row);
        rows.delete(row);
      };
    },
    dispose: () => observer.disconnect(),
  };
}

export interface RowChange {
  delta: number;
  scrollTop: number;
}

/** Compare the reader and the rows in the same, pre-resize coordinates.
 * Each row's new bottom includes its own growth and that of all earlier rows. */
export function anchorCorrection(
  view: HTMLElement,
  changes: ReadonlyMap<HTMLElement, RowChange>
): number {
  if (!changes.size) return 0;
  const currentTop = view.scrollTop;
  const origin = view.getBoundingClientRect().top - currentTop;
  const rows = [];
  for (const [row, change] of changes) {
    if (view.contains(row)) {
      rows.push({
        ...change,
        bottom: row.getBoundingClientRect().bottom - origin,
      });
    }
  }
  // ResizeObserver delivery order need not match visual order.
  rows.sort((a, b) => a.bottom - b.bottom);
  let shift = 0;
  let correction = 0;
  for (const { bottom, delta, scrollTop } of rows) {
    shift += delta;
    const originalBottom = bottom - shift;
    if (originalBottom <= Math.min(scrollTop, currentTop)) correction += delta;
  }
  return correction;
}

export function footerHeight(content: HTMLElement): number {
  let height = 0;
  for (
    let footer = content.nextElementSibling;
    footer;
    footer = footer.nextElementSibling
  ) {
    height += footer.getBoundingClientRect().height;
  }
  return height;
}

// The button ignores empty space at the end of the last turn. Following
// uses the full scroll range, including that space.
export function showJumpButton(
  view: HTMLElement,
  content: HTMLElement,
  turn: Element | null
) {
  const row = turn?.lastElementChild;
  const unfilled =
    turn && row instanceof HTMLElement
      ? Math.max(
          0,
          turn.getBoundingClientRect().bottom -
            row.getBoundingClientRect().bottom
        )
      : 0;
  const contentEnd = content.getBoundingClientRect().bottom - unfilled;
  const viewportEnd =
    view.getBoundingClientRect().bottom - footerHeight(content);
  return contentEnd - viewportEnd > BUTTON_THRESHOLD_PX;
}

export function observeChatLayout(
  view: HTMLElement,
  content: HTMLElement,
  onLayout: () => void
) {
  // A streamed row can outgrow the composer while the turn's min-height
  // still keeps the wrapper the same size.
  const observer = new ResizeObserver(onLayout);
  observer.observe(view);
  observer.observe(content);
  let tracked = new Set<Element>();
  let dirty = true;
  let turn: Element | null = null;
  // Streaming can mutate a subtree many times before the next frame.
  // Refresh subscriptions once when the controller measures the view.
  const latestTurn = () => {
    if (!dirty) return turn;
    dirty = false;
    const turns = content.querySelectorAll("[data-chat-turn]");
    turn = turns.item(turns.length - 1);
    const next = new Set<Element>(Array.from(turn?.children ?? []));
    for (
      let footer = content.nextElementSibling;
      footer;
      footer = footer.nextElementSibling
    ) {
      next.add(footer);
    }
    for (const element of tracked)
      if (!next.has(element)) observer.unobserve(element);
    for (const element of next)
      if (!tracked.has(element)) observer.observe(element);
    tracked = next;
    return turn;
  };
  const mutations = new MutationObserver(() => {
    dirty = true;
    onLayout();
  });
  mutations.observe(view, { childList: true, subtree: true });
  return {
    latestTurn,
    dispose() {
      mutations.disconnect();
      observer.disconnect();
    },
  };
}
