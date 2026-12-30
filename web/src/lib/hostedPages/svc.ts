import type {
  AdminHostedPage,
  EditableHostedPage,
  HostedPageCommentRequest,
  HostedPageCommentView,
  HostedPageCopy,
  HostedPageDetails,
  HostedPageGroupShare,
  HostedPageHandOver,
  HostedPageRestore,
  HostedPageShareRequest,
  HostedPageUserShare,
  PageRequestsReview,
  PageRequestsTurnOn,
  PaginatedReturnAdminHostedPage,
} from "@onyx-ai/shared/api";
import {
  errorHandlingFetcher,
  errorHandlingFetchWith,
  fetchErrorFrom,
} from "@/lib/fetcher";
import { SWR_KEYS } from "@/lib/swr-keys";

export const ADMIN_HOSTED_PAGES_PATH = "/admin/chat-preferences/hosted-pages";
export const SHARED_PAGES_PATH = "/artifacts";
// The most that a list route gives in one response.
const LIST_BATCH = 100;
/** The most characters of a comment, as the server checks. */
export const HOSTED_PAGE_COMMENT_MAX_CHARS = 2000;
/** The most characters of a hosted page's title, as the server checks. */
export const HOSTED_PAGE_TITLE_MAX_CHARS = 200;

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

/** Pins the hosted page to the user's sidebar, or removes the pin. A
 * second call changes nothing. A failed response throws a `FetchError`. */
export async function setHostedPagePinned(
  artifactId: string,
  pinned: boolean
): Promise<void> {
  const response = await fetch(`${SWR_KEYS.hostedPage(artifactId)}/pin`, {
    method: pinned ? "PUT" : "DELETE",
  });
  if (!response.ok)
    throw await fetchErrorFrom(response, "Failed to change the pin.");
}

/** Makes the user's own copy of the hosted page and gives the copy's ID. A
 * failed response throws a `FetchError`. */
export async function duplicateHostedPage(artifactId: string): Promise<string> {
  const response = await fetch(`${SWR_KEYS.hostedPage(artifactId)}/duplicate`, {
    method: "POST",
  });
  if (!response.ok)
    throw await fetchErrorFrom(response, "Failed to duplicate.");
  const copy: HostedPageCopy = await response.json();
  return copy.artifact_id;
}

/** The owner changes the details of a hosted page. A failed response
 * throws a `FetchError`. */
export async function setHostedPageDetails(
  artifactId: string,
  details: HostedPageDetails
): Promise<void> {
  const response = await fetch(`${SWR_KEYS.hostedPage(artifactId)}/details`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(details),
  });
  if (!response.ok)
    throw await fetchErrorFrom(response, "Failed to save the details.");
}

/** Publishes the content of the earlier `version` as the artifact's next
 * version. `current` is the version that the user saw as the current one:
 * the server refuses when it is another one now. A failed response throws
 * a `FetchError`. */
export async function restoreHostedPageVersion(
  artifactId: string,
  version: number,
  current: number
): Promise<void> {
  const body: HostedPageRestore = { expected_current_version: current };
  await errorHandlingFetchWith<null>(
    `${SWR_KEYS.hostedPage(artifactId)}/versions/${version}/restore`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    }
  );
}

/** Every page of the list route `listPath`, latest change first. It reads
 * the list in batches until it has all of it. A failed response throws a
 * `FetchError`. */
async function fetchEveryHostedPage<
  Page extends AdminHostedPage | EditableHostedPage,
>(listPath: string): Promise<Page[]> {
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

/** Every hosted page that the user can edit: their own, and the pages that
 * other users share with them as editor. */
export function fetchEditableHostedPages(): Promise<EditableHostedPage[]> {
  return fetchEveryHostedPage(SWR_KEYS.editableHostedPages);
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

/** Hands a hosted page of any user to another user as an admin. The page
 * keeps its link. A failed response throws a `FetchError`. */
export async function handOverHostedPageAsAdmin(
  artifactId: string,
  userId: string
): Promise<void> {
  const request: HostedPageHandOver = { user_id: userId };
  const response = await fetch(
    `${SWR_KEYS.adminHostedPages}/${encodeURIComponent(artifactId)}/owner`,
    {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(request),
    }
  );
  if (!response.ok)
    throw await fetchErrorFrom(response, "Failed to hand over the artifact.");
}

/** The owner of a hosted page turns the data requests of `version`, the one
 * that the owner reviewed, on for the owner's own login. The answer is the
 * review after the call: `waits_for_owner` is still true when a request
 * cannot run. A failed response throws a `FetchError`. */
export function turnOnHostedPageRequests(
  artifactId: string,
  version: number
): Promise<PageRequestsReview> {
  const body: PageRequestsTurnOn = { version };
  return errorHandlingFetchWith<PageRequestsReview>(
    `${SWR_KEYS.hostedPageRequests(artifactId)}/turn-on`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    }
  );
}

/** A share of a hosted page, with a user or with a user group. */
export type HostedPageShare = HostedPageUserShare | HostedPageGroupShare;

/** The user or the user group of a share of a hosted page. */
export type HostedPageShareTarget =
  | Pick<HostedPageUserShare, "user_id">
  | Pick<HostedPageGroupShare, "group_id">;

/** Who a share is with: the user's email or the group's name. */
export function hostedPageShareName(share: HostedPageShare): string {
  return "user_id" in share ? share.email : share.name;
}

/** A share's own part of its routes. It also tells the shares of one page
 * apart, because a user's id and a group's id can be the same text. */
export function hostedPageShareKey(target: HostedPageShareTarget): string {
  return "user_id" in target
    ? `users/${encodeURIComponent(target.user_id)}`
    : `groups/${target.group_id}`;
}

/** Shares the user's own hosted page with a user or a user group, or changes
 * the role of that share. A failed response throws a `FetchError`. */
export async function setHostedPageShare(
  artifactId: string,
  target: HostedPageShareTarget,
  role: HostedPageShareRequest["role"]
): Promise<void> {
  const request: HostedPageShareRequest = { role };
  const response = await fetch(
    `${SWR_KEYS.hostedPageShares(artifactId)}/${hostedPageShareKey(target)}`,
    {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(request),
    }
  );
  if (!response.ok)
    throw await fetchErrorFrom(response, "Failed to share the artifact.");
}

async function removeShare(url: string): Promise<void> {
  const response = await fetch(url, { method: "DELETE" });
  if (!response.ok)
    throw await fetchErrorFrom(response, "Failed to remove the share.");
}

/** Removes a share of the user's own hosted page. A share that is gone
 * already changes nothing. A failed response throws a `FetchError`. */
export function removeHostedPageShare(
  artifactId: string,
  target: HostedPageShareTarget
): Promise<void> {
  return removeShare(
    `${SWR_KEYS.hostedPageShares(artifactId)}/${hostedPageShareKey(target)}`
  );
}

/** Removes a share of a hosted page of any user as an admin. A failed
 * response throws a `FetchError`, also for a share that is gone already. */
export function removeHostedPageShareAsAdmin(
  artifactId: string,
  target: HostedPageShareTarget
): Promise<void> {
  return removeShare(
    `${SWR_KEYS.adminHostedPages}/${encodeURIComponent(artifactId)}/shares/${hostedPageShareKey(target)}`
  );
}

/** Adds the user's comment to a hosted page. A failed response throws a
 * `FetchError`. */
export async function addHostedPageComment(
  artifactId: string,
  content: string
): Promise<HostedPageCommentView> {
  const request: HostedPageCommentRequest = { content };
  const response = await fetch(SWR_KEYS.hostedPageComments(artifactId), {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(request),
  });
  if (!response.ok)
    throw await fetchErrorFrom(response, "Failed to add the comment.");
  return response.json();
}

function commentUrl(artifactId: string, commentId: string): string {
  return `${SWR_KEYS.hostedPageComments(artifactId)}/${encodeURIComponent(commentId)}`;
}

/** Resolves a comment on a hosted page, or opens it again. A failed
 * response throws a `FetchError`. */
export async function setHostedPageCommentResolved(
  artifactId: string,
  commentId: string,
  resolved: boolean
): Promise<void> {
  const response = await fetch(
    `${commentUrl(artifactId, commentId)}/resolved`,
    { method: resolved ? "PUT" : "DELETE" }
  );
  if (!response.ok)
    throw await fetchErrorFrom(response, "Failed to change the comment.");
}

/** Deletes a comment on a hosted page. A failed response throws a
 * `FetchError`. */
export async function deleteHostedPageComment(
  artifactId: string,
  commentId: string
): Promise<void> {
  const response = await fetch(commentUrl(artifactId, commentId), {
    method: "DELETE",
  });
  if (!response.ok)
    throw await fetchErrorFrom(response, "Failed to delete the comment.");
}
