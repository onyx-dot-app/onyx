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
  onScroll: () => void,
  settle: () => void
) {
  const listeners = new AbortController();
  const options = { passive: true, signal: listeners.signal };
  let held = false;
  let timer: ReturnType<typeof setTimeout> | undefined;
  let moved = false;
  const active = () => held || timer !== undefined;
  const finish = () => {
    if (held || !active()) return;
    clearTimeout(timer);
    timer = undefined;
    moved = false;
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
  const release = () => {
    if (!held) return;
    // A layout adjustment can become visible before its scroll event.
    // Read the final position while it still belongs to this pointer.
    onScroll();
    held = false;
    arm();
  };
  view.addEventListener("scroll", onScroll, options);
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
  view.addEventListener("focusin", start, options);
  view.addEventListener(
    "pointerdown",
    () => {
      held = true;
      start();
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
    moved() {
      moved = true;
      arm();
    },
    reset() {
      clearTimeout(timer);
      timer = undefined;
      moved = false;
    },
    dispose() {
      listeners.abort();
      clearTimeout(timer);
    },
  };
}
