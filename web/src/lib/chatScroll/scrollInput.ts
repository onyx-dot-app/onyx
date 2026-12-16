const SCROLL_KEYS = new Set([
  "ArrowUp",
  "ArrowDown",
  "PageUp",
  "PageDown",
  "Home",
  "End",
  " ",
]);

// Wheel events at the boundary may produce no scrollend. Older browsers
// also need an idle fallback. Each momentum event extends the gesture.
const INPUT_IDLE_MS = 180;

export function listenForScrollInput(
  view: HTMLElement,
  interrupt: () => void,
  onScroll: (user: boolean) => boolean,
  settle: () => void
) {
  const listeners = new AbortController();
  const options = { passive: true, signal: listeners.signal };
  let held = false;
  let scrollbar: { y: number; range: number; top: number } | undefined;
  let timer: ReturnType<typeof setTimeout> | undefined;
  let moved = false;
  const scrolling = () => timer !== undefined;
  const active = () => held || scrolling();
  const reset = () => {
    clearTimeout(timer);
    timer = undefined;
    moved = false;
  };
  const finish = () => {
    if (held || !scrolling()) return;
    // The compositor can move before the final scroll event arrives.
    onScroll(true);
    reset();
    settle();
  };
  const arm = () => {
    clearTimeout(timer);
    timer = setTimeout(finish, INPUT_IDLE_MS);
  };
  const start = () => {
    arm();
    interrupt();
  };
  const release = (event: Event) => {
    if (!held) return;
    if (scrollbar) {
      // Native drags can omit pointermove. A track click can also scroll
      // without moving the pointer, but reflow changes the scroll range.
      const dragged =
        event instanceof MouseEvent && event.clientY !== scrollbar.y;
      const clicked =
        view.scrollTop !== scrollbar.top &&
        view.scrollHeight - view.clientHeight === scrollbar.range;
      if (dragged || clicked) arm();
      scrollbar = undefined;
    }
    onScroll(scrolling());
    held = false;
    if (scrolling()) arm();
    else settle();
  };
  view.addEventListener(
    "scroll",
    () => {
      if (scrollbar && !scrolling()) return;
      const user = scrolling();
      if (onScroll(user) && user) {
        moved = true;
        arm();
      }
    },
    options
  );
  view.addEventListener(
    "wheel",
    (event) => {
      if (!event.ctrlKey && (event.deltaY || !event.deltaX)) start();
    },
    options
  );
  view.addEventListener("touchmove", start, options);
  view.addEventListener(
    "keydown",
    (event) => {
      const target = event.target;
      if (
        target instanceof HTMLElement &&
        (target.isContentEditable || target.closest("input, textarea"))
      )
        return;
      if (SCROLL_KEYS.has(event.key)) start();
    },
    options
  );
  view.addEventListener(
    "focusin",
    () => {
      if (!held) start();
    },
    options
  );
  view.addEventListener(
    "pointerdown",
    (event) => {
      held = true;
      reset();
      interrupt();
      // clientLeft includes a left-side scrollbar in right-to-left layouts.
      if (event.target === view) {
        const x =
          event.clientX - view.getBoundingClientRect().left - view.clientLeft;
        if (x < 0 || x >= view.clientWidth) {
          scrollbar = {
            y: event.clientY,
            range: view.scrollHeight - view.clientHeight,
            top: view.scrollTop,
          };
        }
      }
    },
    options
  );
  window.addEventListener(
    "pointermove",
    (event) => {
      if (held && event.movementY) arm();
    },
    options
  );
  window.addEventListener("pointerup", release, options);
  window.addEventListener("pointercancel", release, options);
  window.addEventListener("blur", release, options);
  view.addEventListener(
    "scrollend",
    () => {
      if (moved) finish();
    },
    options
  );
  return {
    active,
    get held() {
      return held;
    },
    reset,
    dispose() {
      listeners.abort();
      clearTimeout(timer);
    },
  };
}
