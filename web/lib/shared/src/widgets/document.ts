import type { WidgetTheme } from "./theme";

/** Where the chat serves the libraries that a visual can load. */
export const WIDGET_LIBRARY_PATH = "/widget-libs/";

/** The library that morphs a visual's document as the model writes it. */
export const WIDGET_MORPH_LIBRARY = "morphdom.js";

/**
 * The outline icon font's style sheet, which the bridge loads when a
 * visual uses its `ti` classes, for compatibility with Claude models.
 */
export const WIDGET_ICON_STYLES = "tabler-icons.css";

// The font files of the page: Onyx's own, and those that Next.js serves.
const FONT_PATHS = ["/fonts/", "/_next/static/media/"];

/**
 * The frame's content security policy, for its `<meta>` and the iframe's
 * `csp` attribute. It allows inline scripts and styles, the chat's own
 * libraries and fonts, and data and blob images and media. It blocks every
 * connection, child frame, worker, form and `<base>`. An opaque-origin
 * document matches nothing with `'self'`, so the policy names the absolute asset base.
 * `wasm` also allows WebAssembly, which the answer card's compute sandbox needs.
 */
export function widgetContentPolicy(assetBase: string, wasm = false): string {
  return [
    "default-src 'none'",
    `script-src 'unsafe-inline'${wasm ? " 'wasm-unsafe-eval'" : ""} ${assetBase}${WIDGET_LIBRARY_PATH}`,
    `style-src 'unsafe-inline' ${assetBase}${WIDGET_LIBRARY_PATH}${WIDGET_ICON_STYLES}`,
    "img-src data: blob:",
    `font-src data: ${[...FONT_PATHS, WIDGET_LIBRARY_PATH].map((path) => assetBase + path).join(" ")}`,
    "media-src data: blob:",
    "connect-src 'none'",
    "frame-src 'none'",
    "worker-src 'none'",
    "form-action 'none'",
    "base-uri 'none'",
  ].join("; ");
}

// Library URLs that models write from habit, for compatibility with Claude
// models: the frame loads its own copy of the same library instead.
const CDN_LIBRARIES: ReadonlyArray<readonly [RegExp, string]> = [
  [
    /https?:\/\/(?:cdnjs\.cloudflare\.com\/ajax\/libs\/Chart\.js\/|(?:cdn\.jsdelivr\.net\/npm|unpkg\.com)\/chart\.js(?=[@/"'\s>]))[^"'\s>]*/gi,
    "chart.js",
  ],
  [
    /https?:\/\/(?:cdnjs\.cloudflare\.com\/ajax\/libs\/chartjs-adapter-date-fns\/|(?:cdn\.jsdelivr\.net\/npm|unpkg\.com)\/chartjs-adapter-date-fns(?=[@/"'\s>]))[^"'\s>]*/gi,
    "chartjs-adapter-date-fns.js",
  ],
  [
    /https?:\/\/(?:cdnjs\.cloudflare\.com\/ajax\/libs\/d3\/|(?:cdn\.jsdelivr\.net\/npm|unpkg\.com)\/d3(?=[@/"'\s>]))[^"'\s>]*/gi,
    "d3.js",
  ],
];

/**
 * A visual's code with the Chart.js, its date adapter and D3 URLs of public
 * CDNs pointing at
 * the frame's own copies, and without web font links: the frame already
 * has the interface fonts.
 */
export function compatibleWidgetCode(code: string, assetBase: string): string {
  return (
    CDN_LIBRARIES.reduce(
      (text, [pattern, name]) =>
        text.replace(pattern, `${WIDGET_LIBRARY_PATH}${name}`),
      code
    )
      .replace(
        /(["'=]\s*)\/widget-libs\//gi,
        `$1${assetBase}${WIDGET_LIBRARY_PATH}`
      )
      // The frame's copy is another build, served without CORS: the CDN
      // file's integrity hash and a CORS request would block it.
      .replace(/<script\b[^>]*>/gi, (tag) =>
        tag.includes(WIDGET_LIBRARY_PATH)
          ? tag.replace(
              /\s+(?:integrity|crossorigin)(?:\s*=\s*(?:"[^"]*"|'[^']*'|[^\s>]+))?/gi,
              ""
            )
          : tag
      )
      .replace(/<link\b[^>]*fonts\.(?:googleapis|gstatic)\.com[^>]*>/gi, "")
  );
}

/**
 * The part of a visual's code that can show while the model still writes
 * it: without scripts, which run only once the code is complete, and
 * without a last tag that is not closed yet. The bridge removes inline
 * event handlers from what it parses.
 */
export function partialWidgetMarkup(code: string): string {
  const markup = code.replace(/<script\b[\s\S]*?(?:<\/script\s*>|$)/gi, "");
  const lastTag = markup.lastIndexOf("<");
  return lastTag > markup.lastIndexOf(">") ? markup.slice(0, lastTag) : markup;
}

export type WidgetDiagram = "mermaid" | "dil";

export interface WidgetDocumentOptions {
  /** The visual's code, written in full. */
  code: string;
  /**
   * The document starts empty and takes its content from `render` messages:
   * a visual that is still being written, or one that stopped part way.
   */
  live: boolean;
  theme: WidgetTheme;
  /** Absolute instance URL with an encoded path and no trailing slash. */
  assetBase: string;
  /** The frame's secret, which marks its bridge's messages. */
  secret: string;
  /** `@font-face` rules for the theme's fonts (`readWidgetFontFaces`). */
  fontFaces?: string;
  native?: boolean;
  /**
   * The code is a Mermaid diagram or a DIL answer card, which the frame
   * library of that name draws, not HTML.
   */
  diagram?: WidgetDiagram;
  /** An answer card: the message that it answers. */
  question?: string;
  /** An answer card: the values of its last `cardState` message. */
  cardState?: string;
  zoom?: boolean;
  /** A hosted page: it scrolls inside its frame and reports no height. */
  page?: boolean;
  /** A hosted page: the sentence, in the person's language, for a call of a
   * data request whose name is not one. */
  invalidRequest?: string;
}

interface WidgetFrameInit {
  theme: WidgetTheme;
  secret: string;
  native: boolean;
  zoom: boolean;
  page: boolean;
  invalidRequest: string | undefined;
  libraryBase: string;
  diagram: string | undefined;
  question: string | undefined;
  cardState: string | undefined;
}

// `<` cannot end the script element from inside a JSON string.
export function scriptLiteral(value: string | WidgetFrameInit): string {
  return JSON.stringify(value).replace(/</g, "\\u003c");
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
  live,
  theme,
  assetBase,
  secret,
  fontFaces = "",
  native = false,
  diagram,
  question,
  cardState,
  zoom = false,
  page = false,
  invalidRequest,
}: WidgetDocumentOptions): string {
  const variables = Object.entries(theme.variables)
    .map(([name, value]) => `${name}: ${value};`)
    .join(" ");
  const style = `${fontFaces}\n:root { ${variables} color-scheme: ${theme.mode}; }`;
  const libraryBase = assetBase + WIDGET_LIBRARY_PATH;
  const init = scriptLiteral({
    theme,
    secret,
    native,
    zoom,
    page,
    invalidRequest,
    libraryBase,
    diagram: diagram ? code : undefined,
    question,
    cardState,
  });
  const morph = live
    ? `<script src="${libraryBase}${WIDGET_MORPH_LIBRARY}"></script>`
    : "";
  const body = live || diagram ? "" : compatibleWidgetCode(code, assetBase);
  // A failed runtime load must not run visual scripts without the bridge.
  const writeBody = body
    ? `document.write(${scriptLiteral("</head><body>" + body)});`
    : "";
  const start = `window.onyxFrame(${init});${writeBody}`;
  // Older servers can serve a chat with visuals before they serve the runtime.
  const bootstrap = native
    ? `if(typeof window.onyxFrame==="function"){${start}}else{window.ReactNativeWebView.postMessage(JSON.stringify({type:"unavailable",secret:${scriptLiteral(secret)}}));}`
    : start;
  return (
    `<!DOCTYPE html><html data-theme="${theme.mode}" data-mode="${theme.mode}"${theme.reducedMotion ? ' data-motion="reduced"' : ""}><head>` +
    `<meta charset="utf-8">` +
    `<meta http-equiv="Content-Security-Policy" content="${widgetContentPolicy(assetBase, diagram === "dil")}">` +
    `<meta name="referrer" content="no-referrer">` +
    `<meta name="viewport" content="width=device-width, initial-scale=1${native && !zoom ? ", maximum-scale=1, user-scalable=no" : ""}">` +
    `<style>${style}</style>` +
    morph +
    `<script src="${libraryBase}${diagram ? `${diagram}-frame` : "frame"}.js"></script>` +
    `<script>document.currentScript.remove();${bootstrap}</script>` +
    (body ? "</body></html>" : "</head><body></body></html>")
  );
}
