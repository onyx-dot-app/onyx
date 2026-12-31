import type {
  PageRequestResult,
  PageRequestRun,
  PageRequestsReview,
  PageRequestStopCause,
} from "@onyx-ai/shared/api";
import type { PageRequestCall } from "@onyx-ai/shared/widgets";
import {
  errorHandlingFetcher,
  errorHandlingFetchWith,
  FetchError,
} from "@/lib/fetcher";
import { canConnect } from "@/lib/integrations/connect";
import type { MemberIntegration } from "@/lib/integrations/types";
import { SWR_KEYS } from "@/lib/swr-keys";

/** Why Onyx stopped a data request: each `cause` of the run route's
 * `stopped` error (backend `integrations/page_requests.py`). */
export const PAGE_REQUEST_STOP_CAUSES = [
  "action_unavailable",
  "not_a_read",
  "no_access",
  "policy",
  "not_connected",
  "definition_changed",
  "turned_off",
  "not_approved",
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

/** The open question of a hosted page's data requests, which run on the
 * login of the user who has the page open: the user allows the list and
 * connects its apps, or skips. */
export interface PageRequestsAsk {
  artifactId: string;
  review: PageRequestsReview;
  /** Ends the question. The page's calls then go to the server, which stops
   * each one that the user did not allow or cannot run. */
  done: () => void;
}

function waitsForItsApp(request: PageRequestsReview["requests"][number]) {
  return request.cause === "not_connected" || request.cause === "no_access";
}

/** Whether Connect can fix a request of the review for the user: its app is
 * one that the user can connect and has not connected. */
export function canConnectAnApp(
  review: PageRequestsReview,
  members: readonly MemberIntegration[]
): boolean {
  return review.requests.some((request) => {
    if (!waitsForItsApp(request)) return false;
    const member = members.find((item) => item.id === request.integration_id);
    return (
      member !== undefined &&
      member.access.state !== "connected" &&
      canConnect(member)
    );
  });
}

/** Whether an answer of the user makes a request run: Allow for a list that
 * the user did not allow and that has a request with nothing else in its
 * way, or Connect for an app. A list whose every request is stopped for a
 * cause that the user cannot end has none. */
async function hasAnAnswer(review: PageRequestsReview): Promise<boolean> {
  if (!review.approved && review.requests.some(({ cause }) => cause === null))
    return true;
  if (!review.requests.some(waitsForItsApp)) return false;
  return canConnectAnApp(
    review,
    await errorHandlingFetcher<MemberIntegration[]>(SWR_KEYS.integrations)
  );
}

/** Asks the user about the data requests of a hosted page, before the first
 * call of a frame runs: `show` gets the question while an answer of the
 * user can make a request run, and null when it ends. It resolves when the
 * question ends, when there is none to ask, and when the frame goes. A
 * review that does not load asks nothing: the run route still refuses what
 * the user did not allow. */
export async function askBeforeFirstRequest(
  artifactId: string,
  frameGone: AbortSignal,
  show: (ask: PageRequestsAsk | null) => void
): Promise<void> {
  let review: PageRequestsReview;
  try {
    review = await errorHandlingFetcher<PageRequestsReview>(
      SWR_KEYS.hostedPageRequests(artifactId)
    );
    if (!(await hasAnAnswer(review))) return;
  } catch {
    return;
  }
  if (frameGone.aborted) return;
  await new Promise<void>((resolve) => {
    // Skip, the close button and the frame's end can each end it.
    let ended = false;
    const done = () => {
      if (ended) return;
      ended = true;
      frameGone.removeEventListener("abort", done);
      show(null);
      resolve();
    };
    frameGone.addEventListener("abort", done);
    show({ artifactId, review, done });
  });
}

/** Runs a data request of a hosted page on the server, on the login of the
 * user who has the page open, and gives the answer for the page's frame. It asks again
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
