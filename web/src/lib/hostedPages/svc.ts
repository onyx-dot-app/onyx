import type {
  AdminHostedPage,
  PaginatedReturnAdminHostedPage,
} from "@onyx-ai/shared/api";
import { errorHandlingFetcher, fetchErrorFrom } from "@/lib/fetcher";
import { SWR_KEYS } from "@/lib/swr-keys";

export const ADMIN_HOSTED_PAGES_PATH = "/admin/chat-preferences/hosted-pages";
// The most that the list route gives in one response.
const ADMIN_LIST_BATCH = 100;

/** `artifactId` is a UUID, so the path needs no encoding. */
export function hostedPagePath<Id extends string>(
  artifactId: Id
): `/pages/${Id}` {
  return `/pages/${artifactId}`;
}

/** Whether a file of this name can be a hosted page, as the server checks. */
export function canBeHostedPage(fileName: string): boolean {
  return /\.html?$/i.test(fileName);
}

/** Starts or stops the hosting of the user's own HTML chat file as a page.
 * Hosting a hosted page changes nothing. A failed response throws a
 * `FetchError`. */
export async function setChatArtifactHosted(
  artifactId: string,
  hosted: boolean
): Promise<void> {
  const response = await fetch(SWR_KEYS.hostedPageState(artifactId), {
    method: hosted ? "PUT" : "DELETE",
  });
  if (!response.ok)
    throw await fetchErrorFrom(
      response,
      "Failed to change the page's hosting."
    );
}

/** Tells the server that a person opened the hosted page, which keeps the
 * page from the delete of unused pages. A failure shows nothing, because the
 * next open counts. */
export function recordHostedPageOpen(artifactId: string): void {
  fetch(`${SWR_KEYS.hostedPage(artifactId)}/open`, { method: "POST" }).catch(
    () => undefined
  );
}

/** Every hosted page of the workspace, for an admin, latest change first.
 * It reads the list in batches until it has all of it. A failed response
 * throws a `FetchError`. */
export async function fetchHostedPagesAsAdmin(): Promise<AdminHostedPage[]> {
  const pages = new Map<string, AdminHostedPage>();
  for (let batch = 0; ; batch++) {
    const { items, total_items } =
      await errorHandlingFetcher<PaginatedReturnAdminHostedPage>(
        `${SWR_KEYS.adminHostedPages}?page_num=${batch}&page_size=${ADMIN_LIST_BATCH}`
      );
    // A page that changes between two batches moves to the front of the
    // order, so one page can come twice.
    for (const page of items) pages.set(page.artifact_id, page);
    if (items.length < ADMIN_LIST_BATCH || pages.size >= total_items)
      return [...pages.values()];
  }
}

/** Deletes a hosted page of any user as an admin: its file with every
 * version. A failed response throws a `FetchError`. */
export async function deleteHostedPageAsAdmin(
  artifactId: string
): Promise<void> {
  const response = await fetch(
    `${SWR_KEYS.adminHostedPages}/${encodeURIComponent(artifactId)}`,
    { method: "DELETE" }
  );
  if (!response.ok)
    throw await fetchErrorFrom(response, "Failed to delete the page.");
}
