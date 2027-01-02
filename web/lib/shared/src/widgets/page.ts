import {
  buildWidgetDocument,
  scriptLiteral,
  widgetContentPolicy,
  type WidgetDocumentOptions,
} from "./document";
import type {
  PageDataRequest,
  PageRequestCall,
  WidgetMessage,
} from "./messages";

// Runs in the wrapper. The page's bridge posts to its parent, which is the
// wrapper, so the wrapper passes that frame's messages on to its own parent.
const PAGE_FRAME_SCRIPT = `function (page, title) {
  "use strict";
  var host = window.parent;
  var frame = document.createElement("iframe");
  frame.setAttribute("sandbox", "allow-scripts");
  frame.setAttribute("allow", "");
  frame.setAttribute("referrerpolicy", "no-referrer");
  frame.title = title;
  frame.srcdoc = page;
  document.body.appendChild(frame);
  window.addEventListener("message", function (event) {
    if (event.source === frame.contentWindow) host.postMessage(event.data, "*");
  });
}`;

interface PageFrameDocumentOptions extends Pick<
  WidgetDocumentOptions,
  "code" | "theme" | "assetBase" | "secret" | "fontFaces" | "invalidRequest"
> {
  /** The accessible name of the page's frame. */
  title: string;
}

// A frame's own policy cannot stop it from navigating itself, which sends data
// out in the address. The `frame-src 'none'` of the document around it can.
// The frame inherits that document's policy, so a narrower one blocks the page.
export function buildPageFrameDocument({
  title,
  ...page
}: PageFrameDocumentOptions): string {
  const frameArguments = [
    buildWidgetDocument({ ...page, live: false, page: true }),
    title,
  ]
    .map(scriptLiteral)
    .join(",");
  // A wrapper with another color scheme than the page paints an opaque canvas.
  const style = `:root{color-scheme:${page.theme.mode}}html,body{height:100%;margin:0}iframe{display:block;width:100%;height:100%;border:0}`;
  return (
    `<!DOCTYPE html><meta charset="utf-8">` +
    `<meta http-equiv="Content-Security-Policy" content="${widgetContentPolicy(page.assetBase)}">` +
    `<meta name="referrer" content="no-referrer">` +
    `<style>${style}</style>` +
    `<body><script>(${PAGE_FRAME_SCRIPT})(${frameArguments});</script>`
  );
}

/** A page has no chat to prompt. It fills its frame, so it sends no size.
 * Only a page has saved data and data requests. */
export type PageMessage =
  | PageDataRequest
  | PageRequestCall
  | Extract<
      WidgetMessage,
      { type: "ready" | "alive" | "leaving" | "error" | "link" }
    >;

export function toPageMessage(
  message: WidgetMessage | null
): PageMessage | null {
  switch (message?.type) {
    case "ready":
    case "alive":
    case "leaving":
    case "error":
    case "link":
    case "listData":
    case "getData":
    case "setData":
    case "deleteData":
    case "runRequest":
      return message;
    default:
      return null;
  }
}
