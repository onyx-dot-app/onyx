import type {
  KeyboardEvent,
  MutableRefObject,
  ReactNode,
  Ref,
  RefCallback,
} from "react";
import { clsx, type ClassValue } from "clsx";
import { twMerge } from "tailwind-merge";
import copy from "copy-to-clipboard";
import type { RichNodes, RichStr } from "@opal/types";

export function cn(...inputs: ClassValue[]) {
  return twMerge(clsx(inputs));
}

/**
 * Wraps strings for inline markdown parsing by `Text` and other Opal components.
 *
 * Multiple arguments are joined with newlines, so each string renders on its own line:
 * ```tsx
 * markdown("Line one", "Line two", "Line three")
 * ```
 */
export function markdown(...lines: string[]): RichStr {
  return { __brand: "RichStr", raw: lines.join("\n") };
}

/**
 * Title-cases an identifier in snake, kebab or camel case:
 * `confluence_username` → "Confluence Username", `apiKey` → "Api Key".
 */
export function toTitleCase(value: string): string {
  return value
    .replace(/[_-]+/g, " ")
    .replace(/([a-z0-9])([A-Z])/g, "$1 $2")
    .trim()
    .replace(/\b\w/g, (character) => character.toUpperCase());
}

// Common non-ISO-3166 codes → the ISO alpha-2 code whose regional-indicator
// pair has a flag glyph ("UK" has none; the United Kingdom is "GB").
const COUNTRY_CODE_ALIASES = new Map([["UK", "GB"]]);

/**
 * The flag emoji for a two-letter country code: `"fi"` → 🇫🇮. Returns `""`
 * for anything that is not two letters, which would otherwise render junk.
 */
export function countryCodeToFlag(code: string | null | undefined): string {
  if (!code || code.length !== 2) return "";
  const upper = code.toUpperCase();
  const normalized = COUNTRY_CODE_ALIASES.get(upper) ?? upper;
  if (!/^[A-Z]{2}$/.test(normalized)) return "";
  const first = 0x1f1e6 + normalized.charCodeAt(0) - 65;
  const second = 0x1f1e6 + normalized.charCodeAt(1) - 65;
  return String.fromCodePoint(first, second);
}

/**
 * Inline markdown for a code span holding any text, backticks included: the
 * fence is one backtick longer than the longest run inside. Line breaks show
 * as spaces, since a code span cannot cross a line. Use inside `markdown()`,
 * e.g. `markdown(\`Read ${codeSpan(path)}\`)`.
 */
export function codeSpan(text: string): string {
  const line = text.replace(/[\r\n]+/g, " ");
  const longestRun = Math.max(
    0,
    ...(line.match(/`+/g) ?? []).map((run) => run.length)
  );
  const fence = "`".repeat(longestRun + 1);
  return `${fence} ${line} ${fence}`;
}

export function escapeMarkdown(value: string): string {
  return value
    .replace(/[!-/:-@[-`{-~]/g, (character) => `&#${character.charCodeAt(0)};`)
    .replace(/[\r\n]+/g, " ");
}

/**
 * Brands React nodes as deliberate `Text` children.
 *
 * Use for sentences that must embed inline components — the main case is
 * next-intl rich-text output:
 * ```tsx
 * <Text font="main-ui-body" color="text-04">
 *   {richNodes(t.rich("help.text", { link: (chunks) => <a ...>{chunks}</a> }))}
 * </Text>
 * ```
 * Do not use it to pass layout JSX into `Text`; the content must stay inline.
 * A `Content` description is the exception: it renders rich nodes in a
 * `div`, so badges may go there.
 */
export function richNodes(nodes: ReactNode): RichNodes {
  return { __brand: "RichNodes", nodes };
}

export function isRichNodes(value: unknown): value is RichNodes {
  return (
    typeof value === "object" &&
    value !== null &&
    (value as RichNodes).__brand === "RichNodes"
  );
}

export function mergeRefs<T>(...refs: (Ref<T> | undefined)[]): RefCallback<T> {
  return (node: T) => {
    // A callback ref's own cleanup replaces its call with null on detach.
    const cleanups = refs.map((ref) => {
      if (typeof ref === "function") {
        const cleanup = ref(node);
        return typeof cleanup === "function" ? cleanup : () => ref(null);
      }
      if (ref) {
        (ref as MutableRefObject<T | null>).current = node;
        return () => {
          (ref as MutableRefObject<T | null>).current = null;
        };
      }
      return undefined;
    });
    return () => cleanups.forEach((cleanup) => cleanup?.());
  };
}

/** Writes rich and plain text together when the clipboard accepts HTML. */
export async function copyText(text: string, html?: string): Promise<void> {
  if (
    html !== undefined &&
    navigator.clipboard?.write &&
    typeof ClipboardItem !== "undefined"
  ) {
    try {
      await navigator.clipboard.write([
        new ClipboardItem({
          // WebKit treats the first representation as the highest fidelity.
          "text/html": new Blob([html], { type: "text/html" }),
          "text/plain": new Blob([text], { type: "text/plain" }),
        }),
      ]);
      return;
    } catch {
      // A clipboard policy may allow plain text only.
    }
  }
  if (navigator.clipboard?.writeText) {
    await navigator.clipboard.writeText(text);
  } else if (!copy(text)) {
    throw new Error("Failed to copy to clipboard");
  }
}

/**
 * Builds a keyboard handler that mirrors a click on Enter or Space.
 *
 * Pair this with `role="button"` and `tabIndex={0}` on containers that cannot
 * be a real `<button>` — usually because they wrap other interactive elements,
 * and nested buttons are invalid HTML.
 */
export function clickOnKeyDown(
  onClick: () => void
): (event: React.KeyboardEvent) => void {
  return (event: React.KeyboardEvent) => {
    // Keyboard events bubble, so a nested button would fire its own action and
    // this one. Only act when the container itself holds focus.
    if (event.target !== event.currentTarget) return;
    if (event.key !== "Enter" && event.key !== " ") return;
    if (event.repeat) return;
    event.preventDefault();
    onClick();
  };
}

/**
 * Wraps a click handler so the event stops at this element — for controls
 * nested inside a larger click surface (an input's action button, a card's
 * inner control) that must not also trigger the surface.
 */
export function noProp(
  f?: (event: React.MouseEvent) => void
): React.MouseEventHandler {
  return (event) => {
    event.stopPropagation();
    f?.(event);
  };
}

/**
 * The nearest ancestor of `element` that scrolls vertically, or `null` when
 * only the page does.
 */
export function findScrollParent(element: Element): Element | null {
  let node: Element | null = element.parentElement;
  while (node) {
    const { overflowY } = getComputedStyle(node);
    if (overflowY === "auto" || overflowY === "scroll") return node;
    node = node.parentElement;
  }
  return null;
}

/**
 * True when the OS asks for reduced motion or the app forces it with
 * `data-motion="reduced"` on `<html>`, the attribute the `motion-reduce:` and
 * `motion-safe:` variants (`_reference.css`) also read. False on the server.
 */
export function prefersReducedMotion(): boolean {
  if (typeof window === "undefined") return false;
  return (
    document.documentElement.dataset.motion === "reduced" ||
    (typeof window.matchMedia === "function" &&
      window.matchMedia("(prefers-reduced-motion: reduce)")?.matches === true)
  );
}

/**
 * Calls `onChange` when `prefersReducedMotion()` may have changed: the OS
 * setting or the `data-motion` attribute. Returns the unsubscribe.
 */
export function subscribeReducedMotion(onChange: () => void): () => void {
  const query =
    typeof window.matchMedia === "function"
      ? window.matchMedia("(prefers-reduced-motion: reduce)")
      : null;
  query?.addEventListener("change", onChange);
  const observer = new MutationObserver(onChange);
  observer.observe(document.documentElement, {
    attributes: true,
    attributeFilter: ["data-motion"],
  });
  return () => {
    query?.removeEventListener("change", onChange);
    observer.disconnect();
  };
}

/** Where `smoothScroll` goes: to a scroll offset, or by a distance from here. */
export type SmoothScrollTarget = { top: number } | { by: number };

export interface SmoothScrollOptions {
  /** Stop at the current position and resolve when interrupted. */
  signal?: AbortSignal;
  /** How long the scroll takes, in ms. @default 300 */
  duration?: number;
}

// Fast out, slow in, so the view settles gently on the target.
function easeOutCubic(progress: number): number {
  return 1 - (1 - progress) ** 3;
}

/**
 * Smoothly scrolls `container` (`null` for the page) vertically, and resolves
 * when the scroll ends, so a caller can act once the view has settled. Under
 * reduced motion it jumps instead. A scroll that goes nowhere resolves at once.
 */
export function smoothScroll(
  container: Element | null,
  target: SmoothScrollTarget,
  { duration = 300, signal }: SmoothScrollOptions = {}
): Promise<void> {
  const scroller: Element =
    container ?? document.scrollingElement ?? document.documentElement;
  const from = scroller.scrollTop;
  const delta = "by" in target ? target.by : target.top - from;
  if (signal?.aborted || Math.abs(delta) < 1) return Promise.resolve();
  if (prefersReducedMotion() || duration <= 0) {
    scroller.scrollTop = from + delta;
    return Promise.resolve();
  }
  // Native smooth scrolling has no duration, so this steps it per frame.
  return new Promise((resolve) => {
    const start = performance.now();
    function step(now: number) {
      if (signal?.aborted) return resolve();
      const progress = Math.min((now - start) / duration, 1);
      scroller.scrollTop = from + delta * easeOutCubic(progress);
      if (progress < 1) requestAnimationFrame(step);
      else resolve();
    }
    requestAnimationFrame(step);
  });
}

/**
 * `smoothScroll`s the nearest scroll parent of `element` until the element
 * sits in the middle of the view, like `scrollIntoView({ block: "center" })`
 * with an animation.
 */
export function smoothScrollToCenter(
  element: Element,
  options?: SmoothScrollOptions
): Promise<void> {
  const container: Element | null = findScrollParent(element);
  const view = container?.getBoundingClientRect() ?? {
    top: 0,
    height: window.innerHeight,
  };
  const box: DOMRect = element.getBoundingClientRect();
  return smoothScroll(
    container,
    { by: box.top + box.height / 2 - (view.top + view.height / 2) },
    options
  );
}

export type NonEmpty<T> = readonly [T, ...T[]];

/**
 * A pseudo-random generator seeded from a string. Seeded from `useId`, it
 * gives each instance its own choice (e.g. a loader's shape), the same on the server and the client and
 * on every render.
 */
export function seededRandom(seed: string): () => number {
  let state = 2166136261;
  for (let index = 0; index < seed.length; index++) {
    state = Math.imul(state ^ seed.charCodeAt(index), 16777619);
  }
  return () => {
    state = (state + 0x6d2b79f5) | 0;
    let value = Math.imul(state ^ (state >>> 15), 1 | state);
    value = (value + Math.imul(value ^ (value >>> 7), 61 | value)) ^ value;
    return ((value ^ (value >>> 14)) >>> 0) / 4294967296;
  };
}

export function pick<T>(items: NonEmpty<T>, random: () => number): T {
  return items[Math.floor(random() * items.length)] ?? items[0];
}

function scrollWithArrowKeys(event: KeyboardEvent<HTMLElement>) {
  const element = event.currentTarget;
  if (
    event.target !== element ||
    event.altKey ||
    event.ctrlKey ||
    event.metaKey ||
    event.shiftKey ||
    element.scrollWidth <= element.clientWidth
  )
    return;
  if (event.key === "ArrowLeft" || event.key === "ArrowRight") {
    event.preventDefault();
    element.scrollLeft += event.key === "ArrowRight" ? 40 : -40;
  }
}

/**
 * Props for a box that scrolls sideways: a named keyboard stop that the
 * arrow keys scroll, only while the reader can pan the content.
 */
export function horizontalScrollProps(overflows: boolean, label: string) {
  return overflows
    ? {
        role: "group",
        "aria-label": label,
        tabIndex: 0,
        onKeyDown: scrollWithArrowKeys,
      }
    : {};
}
