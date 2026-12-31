import type {
  HostedPageDataEntry,
  HostedPageDataValue,
  HostedPageDataWrite,
} from "@onyx-ai/shared/api";
import type { PageDataRequest, PageRequestCall } from "@onyx-ai/shared/widgets";
import {
  errorHandlingFetcher,
  errorHandlingFetchWith,
  FetchError,
} from "@/lib/fetcher";
import type { PageRequestOutcome } from "@/lib/hostedPages/requests";
import { SWR_KEYS } from "@/lib/swr-keys";

/** A saved value's record as the page's code gets it, in camelCase. */
type PageDataEntry = Omit<HostedPageDataEntry, "updated_at"> & {
  updatedAt: HostedPageDataEntry["updated_at"];
};
type PageDataWritten = Pick<PageDataEntry, "revision" | "updatedAt">;
type PageDataValue = PageDataWritten & Pick<HostedPageDataValue, "value">;
/** What a list, a read, a write and a delete give, in that order. */
type PageDataResult = PageDataEntry[] | PageDataValue | PageDataWritten | null;

/** Why a request failed. The page's code gets it as an error with this
 * `code`. A `conflict` has the value as it is now in `current`, null when
 * the name has none. */
interface PageDataFailure {
  code:
    | "conflict"
    | "invalid"
    | "no_user_action"
    | "read_only"
    | "too_large"
    | "too_many"
    | "unavailable";
  message: string;
  current?: PageDataValue | null;
}

/** What the Onyx page answers a hosted page's saved data request with. */
export type PageDataOutcome =
  | { ok: true; result: PageDataResult }
  | { ok: false; error: PageDataFailure };

export type PageAnswer = PageDataOutcome | PageRequestOutcome;

/** Answers what a hosted page asks of the Onyx page: a request for its
 * saved data, or a call of one of its data requests. `frameGone` ends with
 * the frame that asked, and a call of a data request ends with it. */
export type PageDataHandler = (
  request: PageDataRequest | PageRequestCall,
  frameGone: AbortSignal
) => Promise<PageAnswer>;

export const PAGE_DATA_NO_USER_ACTION =
  "An artifact can change its saved data only after a click or a key press.";
const UNAVAILABLE = "The data is not available now.";

/** A refusal that the Onyx page gives with no request to the server. */
export function refusePageData(
  code: "no_user_action" | "too_many" | "unavailable",
  message: string
): PageDataOutcome {
  return { ok: false, error: { code, message } };
}

/** `handler` for a frame that shows an earlier version of the page: it
 * answers the reads, and refuses each change of the saved data, which
 * belongs to the current version. */
export function earlierVersionPageData(
  handler: PageDataHandler
): PageDataHandler {
  return async (request, frameGone) =>
    request.type === "setData" || request.type === "deleteData"
      ? {
          ok: false,
          error: {
            code: "read_only",
            message: "An earlier version cannot change the saved data.",
          },
        }
      : handler(request, frameGone);
}

/** `name` is a `PAGE_DATA_NAME`, so it is never a dot segment, which the
 * encoding would leave as it is. */
function dataUrl(artifactId: string, name?: string): string {
  const all = `${SWR_KEYS.hostedPage(artifactId)}/data`;
  return name === undefined ? all : `${all}/${encodeURIComponent(name)}`;
}

async function readValue(
  artifactId: string,
  name: string
): Promise<PageDataValue | null> {
  const found = await errorHandlingFetcher<HostedPageDataValue | null>(
    dataUrl(artifactId, name)
  );
  return (
    found && {
      value: found.value,
      revision: found.revision,
      updatedAt: found.updated_at,
    }
  );
}

/** The frame's text for a value is not JSON. A response that is not JSON
 * throws a SyntaxError, which is not the page's error. */
class ValueNotJson extends Error {}

async function run(
  artifactId: string,
  request: PageDataRequest
): Promise<PageDataResult> {
  switch (request.type) {
    case "listData": {
      const entries = await errorHandlingFetcher<HostedPageDataEntry[]>(
        dataUrl(artifactId)
      );
      return entries.map(({ name, revision, size, updated_at }) => ({
        name,
        revision,
        size,
        updatedAt: updated_at,
      }));
    }
    case "getData":
      return readValue(artifactId, request.name);
    case "setData": {
      let value: unknown;
      try {
        value = JSON.parse(request.json);
      } catch {
        throw new ValueNotJson();
      }
      const write: HostedPageDataWrite = { value, revision: request.revision };
      const entry = await errorHandlingFetchWith<HostedPageDataEntry>(
        dataUrl(artifactId, request.name),
        {
          method: "PUT",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(write),
        }
      );
      return { revision: entry.revision, updatedAt: entry.updated_at };
    }
    case "deleteData":
      await errorHandlingFetchWith<null>(
        `${dataUrl(artifactId, request.name)}?revision=${request.revision}`,
        { method: "DELETE" }
      );
      return null;
  }
}

function failure(cause: unknown): PageDataFailure {
  if (cause instanceof ValueNotJson)
    return { code: "invalid", message: "A saved value must be JSON." };
  if (!(cause instanceof FetchError))
    return { code: "unavailable", message: UNAVAILABLE };
  const { status, message } = cause;
  if (status === 409) return { code: "conflict", message };
  if (status === 413) return { code: "too_large", message };
  if (status === 400 || status === 422) return { code: "invalid", message };
  if (cause.info?.error_code === "INSUFFICIENT_PERMISSIONS")
    return { code: "read_only", message };
  return { code: "unavailable", message };
}

/** Runs a hosted page's saved data request on the server, as the user who
 * has the page open, and gives the answer for the page's frame. It never
 * rejects. */
export async function answerPageData(
  artifactId: string,
  request: PageDataRequest
): Promise<PageDataOutcome> {
  try {
    return { ok: true, result: await run(artifactId, request) };
  } catch (cause) {
    const error = failure(cause);
    if (error.code !== "conflict" || request.type === "listData")
      return { ok: false, error };
    // The page gets the value that refused its write, to write again from
    // it. A later write can change the value before this read: the page
    // then gets that later value with its own revision.
    try {
      const current = await readValue(artifactId, request.name);
      return { ok: false, error: { ...error, current } };
    } catch (readCause) {
      return { ok: false, error: failure(readCause) };
    }
  }
}
