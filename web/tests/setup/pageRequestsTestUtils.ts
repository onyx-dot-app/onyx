import type {
  PageRequestReview,
  PageRequestsReview,
} from "@onyx-ai/shared/api";

/** A data request of a hosted page that can run on the user's login. */
export function makePageRequest(
  overrides: Partial<PageRequestReview> = {}
): PageRequestReview {
  return {
    name: "open_issues",
    integration_id: 1,
    app: "GitHub",
    action: "List issues",
    arguments: { repo: "onyx" },
    cause: null,
    ...overrides,
  };
}

/** The review of a hosted page whose list the user allowed. */
export function makePageRequestsReview(
  overrides: Partial<PageRequestsReview> = {}
): PageRequestsReview {
  return {
    version: 3,
    list_hash: "hash-1",
    approved: true,
    requests: [makePageRequest()],
    ...overrides,
  };
}
