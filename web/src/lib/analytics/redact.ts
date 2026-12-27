import type { CaptureResult, CapturedNetworkRequest } from "posthog-js";
import { SSO_SIGN_IN_TEST_PATH } from "@/lib/sso/utils";

const CREDENTIAL_PARAMS = ["token"];

const URL_PROPERTIES = [
  "$current_url",
  "$referrer",
  "$initial_current_url",
  "$initial_referrer",
  "$session_entry_url",
  "$session_entry_referrer",
];

const RELATIVE_BASE = "http://relative.invalid";

// A page whose fragment holds a result with an email address.
const FRAGMENT_RESULT_PATHS = [SSO_SIGN_IN_TEST_PATH];

/** `url` with credential query values replaced, absolute or relative. */
export function redactUrl(url: string): string {
  let parsed: URL;
  try {
    parsed = new URL(url, RELATIVE_BASE);
  } catch {
    return url;
  }
  const credentials = CREDENTIAL_PARAMS.filter((name) =>
    parsed.searchParams.has(name)
  );
  const hasResult =
    parsed.hash !== "" && FRAGMENT_RESULT_PATHS.includes(parsed.pathname);
  if (credentials.length === 0 && !hasResult) return url;
  for (const name of credentials) parsed.searchParams.set(name, "redacted");
  if (hasResult) parsed.hash = "";
  if (parsed.origin === RELATIVE_BASE && !url.startsWith(RELATIVE_BASE)) {
    return `${parsed.pathname}${parsed.search}${parsed.hash}`;
  }
  return parsed.toString();
}

/**
 * PostHog `before_send` hook: every event carries the page URL, so a
 * credential in the query would reach analytics with any event, not only
 * page views.
 */
export function redactEventUrls(
  event: CaptureResult | null
): CaptureResult | null {
  if (event === null) return null;
  for (const bag of [event.properties, event.$set, event.$set_once]) {
    if (!bag) continue;
    for (const key of URL_PROPERTIES) {
      const value: unknown = bag[key];
      if (typeof value === "string") bag[key] = redactUrl(value);
    }
  }
  return event;
}

/**
 * PostHog `session_recording.maskCapturedNetworkRequestFn`: session replay
 * runs the page URL and each network request's URL (`name`) through it.
 */
export function redactCapturedRequest(
  request: CapturedNetworkRequest
): CapturedNetworkRequest {
  return { ...request, name: redactUrl(request.name) };
}
