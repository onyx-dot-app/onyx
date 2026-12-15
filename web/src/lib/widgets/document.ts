import { WIDGET_BRIDGE_SCRIPT } from "@/lib/widgets/bridge";
import type { WidgetTheme } from "@/lib/widgets/theme";

/** Where the chat serves the libraries that a visual can load. */
export const WIDGET_LIBRARY_PATH = "/widget-libs/";

/** The library that morphs a visual's document as the model writes it. */
export const WIDGET_MORPH_LIBRARY = "morphdom.js";

// The font files of the page: Onyx's own, and those that Next.js serves.
const FONT_PATHS = ["/fonts/", "/_next/static/media/"];

/**
 * The frame's content security policy, for its `<meta>` and the iframe's
 * `csp` attribute. It allows inline scripts and styles, the chat's own
 * libraries and fonts, and data and blob images and media. It blocks every
 * connection, child frame, worker, form and `<base>`. An opaque-origin
 * document matches nothing with `'self'`, so the policy names `origin`.
 */
export function widgetContentPolicy(origin: string): string {
  return [
    "default-src 'none'",
    `script-src 'unsafe-inline' ${origin}${WIDGET_LIBRARY_PATH}`,
    "style-src 'unsafe-inline'",
    "img-src data: blob:",
    `font-src data: ${FONT_PATHS.map((path) => origin + path).join(" ")}`,
    "media-src data: blob:",
    "connect-src 'none'",
    "frame-src 'none'",
    "worker-src 'none'",
    "form-action 'none'",
    "base-uri 'none'",
  ].join("; ");
}

/**
 * The part of a visual's code that can show while the model still writes
 * it: without scripts or inline event handlers, which run and bind only
 * once the code is complete, and without a last tag that is not closed yet.
 */
export function partialWidgetMarkup(code: string): string {
  const markup = code
    .replace(/<script\b[\s\S]*?(?:<\/script\s*>|$)/gi, "")
    .replace(/<[^>]*>/g, (tag) =>
      tag.replace(/\s+on[a-z]+\s*=\s*(?:"[^"]*"|'[^']*'|[^\s>]+)/gi, "")
    );
  const lastTag = markup.lastIndexOf("<");
  return lastTag > markup.lastIndexOf(">") ? markup.slice(0, lastTag) : markup;
}

/**
 * The frame's base styles, under the visual's own: every rule is in
 * `:where()`, which adds no specificity. Plain HTML then reads as Onyx: its
 * font, text sizes, buttons, fields, sliders and tables, and a few helper
 * classes (`card`, `label`, `stat`, `grid`). Code that is one `<svg>` root
 * element is an SVG drawing: it fills the width.
 */
const BASE_STYLE = `
html, body { margin: 0; padding: 0; background: transparent; }
body { color: var(--color-text); font: 400 14px/1.5 var(--font-sans); overflow-wrap: break-word; -webkit-font-smoothing: antialiased; }
:where(body > svg:only-child) { display: block; width: 100%; height: auto; }
:where(h1, h2, h3, h4) { margin: 0 0 8px; font-weight: 500; line-height: 1.3; }
:where(h1) { font-size: 20px; } :where(h2) { font-size: 17px; } :where(h3) { font-size: 15px; } :where(h4) { font-size: 14px; }
:where(p) { margin: 0 0 8px; }
:where(small, .label) { font-size: 13px; color: var(--color-text-muted); }
:where(.card) { border: 1px solid var(--color-border); border-radius: var(--radius); padding: 16px 20px; }
:where(.stat) { font-size: 24px; font-weight: 500; line-height: 1.2; font-variant-numeric: tabular-nums; }
:where(.grid) { display: grid; grid-template-columns: repeat(auto-fit, minmax(160px, 1fr)); gap: 12px; }
:where(button) { font: inherit; font-weight: 500; color: var(--color-text); background: transparent; border: 1px solid var(--color-border); border-radius: 8px; padding: 6px 14px; cursor: pointer; transition: background-color 0.15s, opacity 0.15s; }
:where(button:hover) { background: var(--color-surface); }
:where(button.primary, button[type="submit"]) { color: var(--color-background); background: var(--color-text); border-color: transparent; }
:where(button.primary:hover, button[type="submit"]:hover) { background: var(--color-text); opacity: 0.85; }
:where(button:disabled) { opacity: 0.5; cursor: default; }
:where(input:not([type]), input[type="text"], input[type="number"], input[type="email"], input[type="search"], input[type="date"], input[type="time"], input[type="month"], select, textarea) { font: inherit; color: var(--color-text); background: transparent; border: 1px solid var(--color-border); border-radius: 8px; padding: 6px 10px; min-height: 34px; box-sizing: border-box; }
:where(select) { appearance: none; padding-right: 30px; background: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='12' height='12' fill='none' stroke='%23888' stroke-width='1.5'%3E%3Cpath d='M3 4.5l3 3 3-3'/%3E%3C/svg%3E") no-repeat right 10px center; }
:where(select option) { color: var(--color-text); background: var(--color-background); }
:where(input, select, textarea, button):focus-visible { outline: 2px solid var(--color-accent); outline-offset: 1px; }
:where(input[type="checkbox"], input[type="radio"]) { accent-color: var(--color-accent); }
:where(label) { color: var(--color-text); }
:where(input[type="range"]) { --onyx-range-track: color-mix(in srgb, var(--color-text-muted) 35%, transparent); appearance: none; -webkit-appearance: none; width: 100%; height: 20px; margin: 0; background: transparent; cursor: pointer; }
:where(input[type="range"])::-webkit-slider-runnable-track { height: 4px; border-radius: 2px; background: linear-gradient(to right, var(--color-accent) var(--onyx-range-fill, 0%), var(--onyx-range-track) var(--onyx-range-fill, 0%)); }
:where(input[type="range"])::-webkit-slider-thumb { -webkit-appearance: none; width: 16px; height: 16px; margin-top: -6px; border-radius: 50%; background: var(--color-accent); border: 2px solid var(--color-background); box-sizing: border-box; }
:where(input[type="range"])::-moz-range-track { height: 4px; border-radius: 2px; background: var(--onyx-range-track); }
:where(input[type="range"])::-moz-range-progress { height: 4px; border-radius: 2px; background: var(--color-accent); }
:where(input[type="range"])::-moz-range-thumb { width: 12px; height: 12px; border-radius: 50%; background: var(--color-accent); border: 2px solid var(--color-background); }
:where(table) { width: 100%; border-collapse: collapse; font-variant-numeric: tabular-nums; }
:where(th) { font-size: 13px; font-weight: 500; color: var(--color-text-muted); text-align: left; }
:where(th, td) { padding: 8px 12px; border-bottom: 1px solid var(--color-border); }
:where(code) { font-family: var(--font-mono); font-size: 13px; }
`;

interface WidgetDocumentOptions {
  /** The visual's code, written in full or in part. */
  code: string;
  /** `code` is written in full: its scripts run. */
  complete: boolean;
  /**
   * The document starts empty and takes its content from `render` messages
   * as the model writes it.
   */
  live: boolean;
  theme: WidgetTheme;
  /** The chat page's origin, such as `https://onyx.example.com`. */
  origin: string;
  /** The frame's secret, which marks its bridge's messages. */
  secret: string;
  /** `@font-face` rules for the theme's fonts (`readWidgetFontFaces`). */
  fontFaces?: string;
}

/**
 * A visual's whole document, for the frame's `srcdoc`. A fixed prologue
 * comes before any of the visual's code: the doctype, the content security
 * policy, the theme and base style, and the bridge script. The code follows
 * as the body. A doctype, `<head>`, `<meta>` or `<base>` in the code cannot
 * come before the policy, and the policy can only be made stricter by the
 * code.
 */
export function buildWidgetDocument({
  code,
  complete,
  live,
  theme,
  origin,
  secret,
  fontFaces = "",
}: WidgetDocumentOptions): string {
  const variables = Object.entries(theme.variables)
    .map(([name, value]) => `${name}: ${value};`)
    .join(" ");
  const style = `${fontFaces}\n:root { ${variables} color-scheme: ${theme.mode}; }${BASE_STYLE}`;
  // `<` cannot end the script element from inside a JSON string.
  const init = JSON.stringify({ theme, secret }).replace(/</g, "\\u003c");
  const morph = live
    ? `<script src="${origin}${WIDGET_LIBRARY_PATH}${WIDGET_MORPH_LIBRARY}"></script>`
    : "";
  const body = live ? "" : complete ? code : partialWidgetMarkup(code);
  return (
    `<!DOCTYPE html><html data-theme="${theme.mode}"><head>` +
    `<meta charset="utf-8">` +
    `<meta http-equiv="Content-Security-Policy" content="${widgetContentPolicy(origin)}">` +
    `<meta name="referrer" content="no-referrer">` +
    `<meta name="viewport" content="width=device-width, initial-scale=1">` +
    `<style>${style}</style>` +
    morph +
    `<script>(${WIDGET_BRIDGE_SCRIPT})(${init});</script>` +
    `</head><body>${body}</body></html>`
  );
}
