import { fetchErrorFrom } from "@/lib/fetcher";

/** `artifactId` is a UUID, so the path needs no encoding. */
export function hostedPagePath<Id extends string>(
  artifactId: Id
): `/app/pages/${Id}` {
  return `/app/pages/${artifactId}`;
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
  const response = await fetch(
    `/api/chat/artifacts/${encodeURIComponent(artifactId)}/page`,
    { method: hosted ? "PUT" : "DELETE" }
  );
  if (!response.ok)
    throw await fetchErrorFrom(
      response,
      "Failed to change the page's hosting."
    );
}
