import { fetchErrorFrom } from "@/lib/fetcher";
import { SWR_KEYS } from "@/lib/swr-keys";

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
