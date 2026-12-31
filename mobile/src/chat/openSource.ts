// Where a source opens. Inline marker taps use `openUrl` directly (the `[[n]](url)` marker already
// carries the doc URL); source-row taps use `openSource`, which also handles link-less file docs.

import * as WebBrowser from "expo-web-browser";

import { getInstanceUrl } from "@/api/config";
import { SearchDoc } from "@/chat/contracts/documents";
import { toast } from "@/hooks/useToast";

export type SourceTarget =
  | { kind: "browser"; url: string }
  | { kind: "file"; fileId: string }
  | { kind: "none" };

const HTTP_RE = /^https?:\/\//i;
// The path of a hosted page on the Onyx server, as an answer can link to it.
const HOSTED_PAGE_PATH_RE = /^\/artifacts\/[^/?#]+$/;

export function isHttpUrl(url: string): boolean {
  return HTTP_RE.test(url);
}

export function documentTarget(doc: SearchDoc): SourceTarget {
  if (doc.link && isHttpUrl(doc.link))
    return { kind: "browser", url: doc.link };
  if (doc.file_id) return { kind: "file", fileId: doc.file_id };
  return { kind: "none" };
}

// The address that a link opens in the browser, or null for a link that does not open. A hosted
// page has no view in this app, so its path opens the page on the Onyx server.
export function browserUrl(url: string): string | null {
  if (isHttpUrl(url)) return url;
  if (HOSTED_PAGE_PATH_RE.test(url)) return `${getInstanceUrl()}${url}`;
  return null;
}

// In-app browser (SFSafariViewController / Chrome Custom Tabs) — keeps the user in the app.
export function openUrl(url: string): void {
  const target = browserUrl(url);
  if (target === null) return;
  void WebBrowser.openBrowserAsync(target).catch(() => {
    toast.error("Couldn't open this link.");
  });
}

export function openSource(doc: SearchDoc): void {
  const target = documentTarget(doc);
  switch (target.kind) {
    case "browser":
      openUrl(target.url);
      break;
    case "file":
      // File/internal source with no public link; no mobile doc preview yet.
      toast.info("Preview isn't available on mobile yet.");
      break;
    case "none":
      break;
  }
}
