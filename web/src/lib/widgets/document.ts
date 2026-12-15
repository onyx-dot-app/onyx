import { WIDGET_BRIDGE_SCRIPT } from "@/lib/widgets/bridge";
import type { WidgetTheme, WidgetVariables } from "@/lib/widgets/theme";

/** Where the chat serves the libraries that a visual can load. */
export const WIDGET_LIBRARY_PATH = "/widget-libs/";

// The font files of the page: Onyx's own, and those that Next.js serves.
const FONT_PATHS = ["/fonts/", "/_next/static/media/"];

export type WidgetMode = "svg" | "html";

/** Code that starts with `<svg` is an SVG drawing; other code is HTML. */
export function widgetMode(code: string): WidgetMode {
  return code.trimStart().startsWith("<svg") ? "svg" : "html";
}

interface WidgetDocumentOptions {
  code: string;
  theme: WidgetTheme;
  /** The chat page's origin, such as `https://onyx.example.com`. */
  origin: string;
  /** `@font-face` rules for the theme's fonts (`readWidgetFontFaces`). */
  fontFaces?: string;
  /** A file to save: library paths become absolute URLs on `origin`. */
  download?: boolean;
}

/**
 * A visual's whole document, for the frame's `srcdoc` or a saved `.html`
 * file. A fixed prologue comes before any of the visual's code: the doctype,
 * the content security policy, the theme style and the bridge script. The
 * code follows as the body. A doctype, `<head>`, `<meta>` or `<base>` in the
 * code cannot come before the policy, and the policy can only be made
 * stricter by the code.
 *
 * The policy allows inline scripts and styles, the chat's own libraries and
 * fonts, and data and blob images and media. It blocks every connection,
 * child frame, worker, form and `<base>`. An opaque-origin document matches
 * nothing with `'self'`, so the policy names `origin`.
 */
export function buildWidgetDocument({
  code,
  theme,
  origin,
  fontFaces = "",
  download = false,
}: WidgetDocumentOptions): string {
  const policy = [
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
  const variables = Object.entries(theme.variables)
    .map(([name, value]) => `${name}: ${value};`)
    .join(" ");
  const style = [
    fontFaces,
    `:root { ${variables} color-scheme: ${theme.mode}; }`,
    "html, body { margin: 0; padding: 0; background: transparent; }",
    "body { color: var(--color-text); font-family: var(--font-sans); font-size: 14px; line-height: 1.5; overflow-wrap: break-word; }",
    "body > svg { display: block; max-width: 100%; height: auto; }",
  ].join("\n");
  // `<` cannot end the script element from inside a JSON string.
  const initialTheme = JSON.stringify(theme).replace(/</g, "\\u003c");
  // A saved file has no page to resolve a path against.
  const body = download
    ? code.replace(
        /(["'])\/widget-libs\//g,
        `$1${origin}${WIDGET_LIBRARY_PATH}`
      )
    : code;
  return (
    `<!DOCTYPE html><html data-theme="${theme.mode}"><head>` +
    `<meta charset="utf-8">` +
    `<meta http-equiv="Content-Security-Policy" content="${policy}">` +
    `<meta name="referrer" content="no-referrer">` +
    `<meta name="viewport" content="width=device-width, initial-scale=1">` +
    `<style>${style}</style>` +
    `<script>(${WIDGET_BRIDGE_SCRIPT})(${initialTheme});</script>` +
    `</head><body>${body}</body></html>`
  );
}

/**
 * An SVG visual as a file: the theme's variables in a `<style>` as the first
 * child of the root `<svg>`, so the drawing keeps its colours outside the
 * chat.
 */
export function buildWidgetSvgDownload(
  code: string,
  variables: WidgetVariables
): string {
  const style = `<style>:root { ${Object.entries(variables)
    .map(([name, value]) => `${name}: ${value};`)
    .join(" ")} }</style>`;
  return code
    .trimStart()
    .replace(
      /^<svg\b[^>]*>/,
      (open) =>
        (/\sxmlns=/.test(open)
          ? open
          : open.replace(/^<svg/, '<svg xmlns="http://www.w3.org/2000/svg"')) +
        style
    );
}
