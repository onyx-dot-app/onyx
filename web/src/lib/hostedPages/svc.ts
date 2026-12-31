import type {
  AdminHostedPage,
  PaginatedReturnAdminHostedPage,
} from "@onyx-ai/shared/api";
import { errorHandlingFetcher, fetchErrorFrom } from "@/lib/fetcher";
import { SWR_KEYS } from "@/lib/swr-keys";

export const SHARED_PAGES_PATH = "/artifacts";
// The most that a list route gives in one response.
const LIST_BATCH = 100;

/** `artifactId` is a UUID, so the path needs no encoding. */
export function hostedPagePath<Id extends string>(
  artifactId: Id
): `${typeof SHARED_PAGES_PATH}/${Id}` {
  return `${SHARED_PAGES_PATH}/${artifactId}`;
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
      "Failed to publish or delete the artifact."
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

/** Every page of the list route `listPath`, latest change first. It reads
 * the list in batches until it has all of it. A failed response throws a
 * `FetchError`. */
async function fetchEveryHostedPage<Page extends AdminHostedPage>(
  listPath: string
): Promise<Page[]> {
  const pages = new Map<string, Page>();
  for (let batch = 0; ; batch++) {
    const { items, total_items } = await errorHandlingFetcher<
      Pick<PaginatedReturnAdminHostedPage, "total_items"> & { items: Page[] }
    >(`${listPath}?page_num=${batch}&page_size=${LIST_BATCH}`);
    // A page that changes between two batches moves to the front of the
    // order, so one page can come twice.
    for (const page of items) pages.set(page.artifact_id, page);
    if (items.length < LIST_BATCH || pages.size >= total_items)
      return [...pages.values()];
  }
}

/** Every hosted page of the workspace, for an admin. */
export function fetchHostedPagesAsAdmin(): Promise<AdminHostedPage[]> {
  return fetchEveryHostedPage(SWR_KEYS.adminHostedPages);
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
    throw await fetchErrorFrom(response, "Failed to delete the artifact.");
}
