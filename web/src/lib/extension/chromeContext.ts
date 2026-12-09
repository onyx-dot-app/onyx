import { CHROME_MESSAGE } from "@/lib/extension/constants";

/** The side panel's window and tab in Chrome, as the extension reports them. */
export interface ChromeContext {
  installation_id: string;
  window_id: number;
  tab_id: number;
}

let latest: ChromeContext | null = null;

export function getChromeContext(): ChromeContext | null {
  return latest;
}

/** Keeps the context of a `BROWSER_CONTEXT` message; ignores other data. */
export function rememberChromeContext({ data }: MessageEvent<unknown>): void {
  if (
    typeof data === "object" &&
    data !== null &&
    "type" in data &&
    data.type === CHROME_MESSAGE.BROWSER_CONTEXT &&
    "installation_id" in data &&
    typeof data.installation_id === "string" &&
    "window_id" in data &&
    typeof data.window_id === "number" &&
    "tab_id" in data &&
    typeof data.tab_id === "number"
  )
    latest = {
      installation_id: data.installation_id,
      window_id: data.window_id,
      tab_id: data.tab_id,
    };
}
