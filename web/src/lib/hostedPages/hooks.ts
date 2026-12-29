import { useCallback, useEffect, useMemo } from "react";
import { useTranslations } from "next-intl";
import useSWR, { useSWRConfig } from "swr";
import type {
  HostedPageRole,
  HostedPageState,
  OwnHostedPage,
} from "@onyx-ai/shared/api";
import { errorHandlingFetcher, FetchError } from "@/lib/fetcher";
import { answerPageData, type PageDataHandler } from "@/lib/hostedPages/data";
import {
  fetchOwnHostedPages,
  recordHostedPageOpen,
  setChatArtifactHosted,
} from "@/lib/hostedPages/svc";
import { SWR_KEYS } from "@/lib/swr-keys";

const ROLE_LABEL_KEYS = {
  VIEWER: "role.viewer.label",
  COMMENTER: "role.commenter.label",
  EDITOR: "role.editor.label",
  OWNER: "role.owner.label",
} as const satisfies Record<HostedPageRole, string>;

/** Names a role on a hosted page, such as Viewer. */
export function useHostedPageRoleLabel(): (role: HostedPageRole) => string {
  const t = useTranslations("chat.hostedPage");
  return (role) => t(ROLE_LABEL_KEYS[role]);
}

/** Whether the user's own chat artifact `artifactId` is a hosted page: null
 * until the first read ends, false for no artifact. */
export function useIsHostedPage(artifactId: string | null): boolean | null {
  // Revalidation stays on: another browser tab can stop the hosting, and this
  // read learns of it only on focus or on mount.
  const { data, error } = useSWR<HostedPageState, Error>(
    artifactId === null ? null : SWR_KEYS.hostedPageState(artifactId),
    errorHandlingFetcher,
    { shouldRetryOnError: false }
  );
  if (artifactId === null) return false;
  // SWR keeps the last state when a later read fails. A read that the server
  // refuses (the setting off, a deleted chat) ends a page that ran.
  if (error instanceof FetchError && error.status >= 400 && error.status < 500)
    return false;
  if (data) return data.hosted;
  return error ? false : null;
}

/** The user's own hosted pages, latest change first. No request while
 * `enabled` is false: the server refuses it while hosted pages are off. */
export function useOwnHostedPages(enabled: boolean) {
  return useSWR<OwnHostedPage[], Error>(
    enabled ? SWR_KEYS.ownHostedPages : null,
    fetchOwnHostedPages
  );
}

/** Reports one open of the hosted page `artifactId` when the page starts to
 * run here. Null reports nothing. */
export function useRecordHostedPageOpen(artifactId: string | null): void {
  useEffect(() => {
    if (artifactId !== null) recordHostedPageOpen(artifactId);
  }, [artifactId]);
}

/** Answers the saved data requests of the hosted page `artifactId`, for a
 * `PageDataContext` around the page's frame. Null answers none. */
export function usePageData(artifactId: string | null): PageDataHandler | null {
  return useMemo(
    () =>
      artifactId === null
        ? null
        : (request) => answerPageData(artifactId, request),
    [artifactId]
  );
}

/** Reads the hosted state of each artifact in `artifactIds` again, when a
 * chat tool call hosts it. A message owns it, not the call's step, because a
 * folded timeline does not mount its steps. */
export function useRefreshHostedPages(artifactIds: readonly string[]): void {
  const { mutate } = useSWRConfig();
  const hostedKey = artifactIds.join(",");
  useEffect(() => {
    if (!hostedKey) return;
    for (const artifactId of new Set(hostedKey.split(","))) {
      void mutate(SWR_KEYS.hostedPageState(artifactId));
    }
  }, [hostedKey, mutate]);
}

/** Starts or stops the hosting of a chat artifact, then writes the state that
 * `useIsHostedPage` reads. Call it outside a `FilePreviewScope`, whose cache
 * the panel does not read. */
export function useSetChatArtifactHosted(): (
  artifactId: string,
  hosted: boolean
) => Promise<void> {
  const { mutate } = useSWRConfig();
  return useCallback(
    async (artifactId, hosted) => {
      await setChatArtifactHosted(artifactId, hosted);
      const state: HostedPageState = { hosted };
      void mutate(SWR_KEYS.hostedPageState(artifactId), state, {
        revalidate: false,
      });
      // A stop removes the shares, so a page hosted again starts with none.
      if (!hosted)
        void mutate(SWR_KEYS.hostedPageShares(artifactId), undefined, {
          revalidate: false,
        });
    },
    [mutate]
  );
}
