import type {
  PageRequestResult,
  PageRequestRun,
  PageRequestStopCause,
} from "@onyx-ai/shared/api";
import type { PageRequestCall } from "@onyx-ai/shared/widgets";
import { errorHandlingFetchWith, FetchError } from "@/lib/fetcher";
import { SWR_KEYS } from "@/lib/swr-keys";

/** Why Onyx stopped a data request: each `cause` of the run route's
 * `stopped` error (backend `integrations/page_requests.py`). */
export const PAGE_REQUEST_STOP_CAUSES = [
  "owner_inactive",
  "action_unavailable",
  "not_a_read",
  "no_access",
  "policy",
  "not_connected",
  "definition_changed",
  "connection_changed",
  "turned_off",
  "owner_changed",
] as const satisfies readonly PageRequestStopCause[];

/** The code that the page's code gets for each `reason` of the run route's
 * errors. The Onyx page asks again after `in_progress`, so the page gets
 * `busy` only when the answer did not come in time. */
export const PAGE_REQUEST_REASON_CODES = {
  unknown_request: "unknown_request",
  stale_version: "stale_version",
  stopped: "stopped",
  failed: "failed",
  too_large: "too_large",
  in_progress: "busy",
} as const;
type PageRequestReason = keyof typeof PAGE_REQUEST_REASON_CODES;

/** `unavailable`: no answer with a reason, such as a page that the person
 * can no longer open, or no connection. */
export type PageRequestCode =
  | (typeof PAGE_REQUEST_REASON_CODES)[PageRequestReason]
  | "unavailable";

/** Why a call gave no result. The page's code gets it as an error with this
 * `code`, and for `stopped` with the `cause`. */
export interface PageRequestFailure {
  code: PageRequestCode;
  message: string;
  cause?: PageRequestStopCause;
}

/** A result as the page's code gets it, in camelCase. */
interface PageRequestData {
  result: PageRequestResult["result"];
  fetchedAt: PageRequestResult["fetched_at"];
}

/** What the Onyx page answers a hosted page's call of a data request with. */
export type PageRequestOutcome =
  | { ok: true; result: PageRequestData }
  | { ok: false; error: PageRequestFailure };

/** The page that calls, as the Onyx page knows it. The frame gives none of
 * this. */
export interface PageRequestTarget {
  artifactId: string;
  /** The version that the frame shows. Null: not known, so no call runs. */
  version: number | null;
  /** The text of a failure, in the person's language. */
  describe: (code: PageRequestCode, cause?: PageRequestStopCause) => string;
  /** The server has a newer version than the frame shows. */
  onStale?: () => void;
}

/** How many times the Onyx page asks for one call. The server holds each
 * ask for 3 seconds before it answers `in_progress`, and a call that is
 * lost frees its request after 75 seconds. */
export const PAGE_REQUEST_MAX_TRIES = 25;

function isReason(value: unknown): value is PageRequestReason {
  return (
    typeof value === "string" && Object.hasOwn(PAGE_REQUEST_REASON_CODES, value)
  );
}

function isStopCause(value: unknown): value is PageRequestStopCause {
  return PAGE_REQUEST_STOP_CAUSES.some((cause) => cause === value);
}

/** `name` is a `PAGE_REQUEST_NAME`, so it is one path segment as it is. */
function run(
  artifactId: string,
  version: number,
  name: string,
  signal: AbortSignal
): Promise<PageRequestResult> {
  const body: PageRequestRun = { version };
  return errorHandlingFetchWith<PageRequestResult>(
    `${SWR_KEYS.hostedPage(artifactId)}/requests/${name}/run`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
      signal,
    }
  );
}

/** Runs a data request of a hosted page on the server, as the user who has
 * the page open, and gives the answer for the page's frame. It asks again
 * while another run makes the request's call, until `frameGone` ends. It
 * never rejects. */
export async function answerPageRequest(
  { artifactId, version, describe, onStale }: PageRequestTarget,
  call: PageRequestCall,
  frameGone: AbortSignal
): Promise<PageRequestOutcome> {
  const failure = (
    code: PageRequestCode,
    cause?: PageRequestStopCause
  ): PageRequestOutcome => {
    const error: PageRequestFailure = { code, message: describe(code, cause) };
    if (cause !== undefined) error.cause = cause;
    return { ok: false, error };
  };
  if (version === null) return failure("unavailable");
  for (let tries = 0; tries < PAGE_REQUEST_MAX_TRIES; tries++) {
    if (frameGone.aborted) return failure("unavailable");
    try {
      const { result, fetched_at } = await run(
        artifactId,
        version,
        call.name,
        frameGone
      );
      return { ok: true, result: { result, fetchedAt: fetched_at } };
    } catch (error) {
      const reason = error instanceof FetchError ? error.info?.reason : null;
      if (!isReason(reason)) return failure("unavailable");
      if (reason === "in_progress") continue;
      if (reason === "stale_version") onStale?.();
      const cause = error instanceof FetchError ? error.info?.cause : null;
      return failure(
        PAGE_REQUEST_REASON_CODES[reason],
        reason === "stopped" && isStopCause(cause) ? cause : undefined
      );
    }
  }
  return failure("busy");
}
