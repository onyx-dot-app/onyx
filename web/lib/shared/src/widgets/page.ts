import {
  buildWidgetDocument,
  widgetContentPolicy,
  type WidgetDocumentOptions,
} from "./document";
import { parseWidgetPayload, type WidgetMessage } from "./messages";

// Runs in the wrapper. Only the page frame's messages reach the Onyx page.
const PAGE_FRAME_SCRIPT = `function (page, policy, title) {
  "use strict";
  var host = window.parent;
  var frame = document.createElement("iframe");
  frame.setAttribute("sandbox", "allow-scripts");
  frame.setAttribute("allow", "");
  frame.setAttribute("referrerpolicy", "no-referrer");
  // Chromium holds the frame, and any page it reaches, to this policy.
  frame.setAttribute("csp", policy);
  frame.title = title;
  frame.srcdoc = page;
  document.body.appendChild(frame);
  window.addEventListener("message", function (event) {
    if (event.source === frame.contentWindow) host.postMessage(event.data, "*");
  });
}`;

interface PageFrameDocumentOptions extends Pick<
  WidgetDocumentOptions,
  "code" | "theme" | "assetBase" | "secret" | "fontFaces"
> {
  /** The accessible name of the page's frame. */
  title: string;
}

// A frame's policy cannot stop the frame from navigating itself, which sends
// data out in the address. The `frame-src 'none'` of the document around it
// can. The frame inherits that policy, so the wrapper takes the visual's.
export function buildPageFrameDocument({
  title,
  ...page
}: PageFrameDocumentOptions): string {
  const policy = widgetContentPolicy(page.assetBase);
  const frameArguments = [
    buildWidgetDocument({ ...page, live: false, page: true }),
    policy,
    title,
  ]
    // `<` cannot end the script element from inside a JSON string.
    .map((value) => JSON.stringify(value).replace(/</g, "\\u003c"))
    .join(",");
  return (
    `<!DOCTYPE html><meta charset="utf-8">` +
    `<meta http-equiv="Content-Security-Policy" content="${policy}">` +
    `<meta name="referrer" content="no-referrer">` +
    `<style>html,body{height:100%;margin:0}iframe{display:block;width:100%;height:100%;border:0}</style>` +
    `<body><script>(${PAGE_FRAME_SCRIPT})(${frameArguments});</script>`
  );
}

/** A page has no chat to prompt, and it fills its container, so no size. */
export type PageMessage = Extract<
  WidgetMessage,
  { type: "ready" | "alive" | "leaving" | "error" | "link" }
>;

export function parsePagePayload(
  // oxlint-disable-next-line anti-slop/no-unknown-parameters -- Validates untrusted frame messages at the I/O boundary.
  data: unknown,
  secret: string,
  URLConstructor: new (url: string) => { protocol: string; href: string }
): PageMessage | null {
  const message = parseWidgetPayload(data, secret, URLConstructor);
  switch (message?.type) {
    case "ready":
    case "alive":
    case "leaving":
    case "error":
    case "link":
      return message;
    default:
      return null;
  }
}
