import { useCallback, useEffect, useMemo } from "react";
import { useTranslations } from "next-intl";
import useSWR, { useSWRConfig } from "swr";
import type {
  EditableHostedPage,
  HostedPageRole,
  HostedPageState,
  PageRequestStopCause,
  PinnedHostedPage,
} from "@onyx-ai/shared/api";
import { errorHandlingFetcher, FetchError } from "@/lib/fetcher";
import { answerPageData, type PageDataHandler } from "@/lib/hostedPages/data";
import {
  answerPageRequest,
  type PageRequestCode,
} from "@/lib/hostedPages/requests";
import {
  fetchEditableHostedPages,
  recordHostedPageOpen,
  setChatArtifactHosted,
  setHostedPagePinned,
} from "@/lib/hostedPages/svc";
import { useSettings } from "@/lib/settings/hooks";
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

/** The hosted pages that the user can edit, latest change first. No request
 * while `enabled` is false: the server refuses it while hosted pages are off. */
export function useEditableHostedPages(enabled: boolean) {
  return useSWR<EditableHostedPage[], Error>(
    enabled ? SWR_KEYS.editableHostedPages : null,
    fetchEditableHostedPages
  );
}

/** The hosted pages that the user pinned and can open, earliest pin first.
 * No request while hosted pages are off. */
export function usePinnedHostedPages() {
  const enabled = useSettings().hosted_pages_enabled ?? false;
  return useSWR<PinnedHostedPage[], Error>(
    enabled ? SWR_KEYS.pinnedHostedPages : null,
    errorHandlingFetcher
  );
}

/** Pins a hosted page to the user's sidebar, or removes the pin. The list
 * that `usePinnedHostedPages` reads changes at once, and goes back when the
 * server refuses. Call it outside a `FilePreviewScope`, whose cache the
 * sidebar does not read. */
export function useSetHostedPagePinned(): (
  page: PinnedHostedPage,
  pinned: boolean
) => Promise<void> {
  const { mutate } = useSWRConfig();
  return useCallback(
    async (page, pinned) => {
      await mutate<PinnedHostedPage[]>(
        SWR_KEYS.pinnedHostedPages,
        async () => {
          await setHostedPagePinned(page.artifact_id, pinned);
          return undefined;
        },
        {
          optimisticData: (current) => {
            const others = (current ?? []).filter(
              (other) => other.artifact_id !== page.artifact_id
            );
            return pinned ? [...others, page] : others;
          },
          rollbackOnError: true,
          populateCache: false,
          revalidate: true,
        }
      );
    },
    [mutate]
  );
}

/** Reports one open of the hosted page `artifactId` when the page starts to
 * run here. Null reports nothing. */
export function useRecordHostedPageOpen(artifactId: string | null): void {
  useEffect(() => {
    if (artifactId !== null) recordHostedPageOpen(artifactId);
  }, [artifactId]);
}

const REQUEST_ERROR_KEYS = {
  unknown_request: "error.unknownRequest",
  stale_version: "error.staleVersion",
  stopped: "error.stopped.other",
  failed: "error.failed",
  too_large: "error.tooLarge",
  busy: "error.busy",
  unavailable: "error.unavailable",
} as const satisfies Record<PageRequestCode, string>;

const REQUEST_STOP_KEYS = {
  owner_inactive: "error.stopped.ownerInactive",
  action_unavailable: "error.stopped.actionUnavailable",
  not_a_read: "error.stopped.notARead",
  no_access: "error.stopped.noAccess",
  policy: "error.stopped.policy",
  not_connected: "error.stopped.notConnected",
  definition_changed: "error.stopped.definitionChanged",
  connection_changed: "error.stopped.connectionChanged",
  turned_off: "error.stopped.turnedOff",
  owner_changed: "error.stopped.ownerChanged",
} as const satisfies Record<PageRequestStopCause, string>;

/** Says why a data request of a hosted page is stopped, for a person. */
export function usePageRequestStopText(): (
  cause: PageRequestStopCause
) => string {
  const t = useTranslations("chat.hostedPage.dataRequest");
  return (cause) => t(REQUEST_STOP_KEYS[cause]);
}

/** Answers the hosted page `artifactId`, for a `PageDataContext` around its
 * frame: its saved data, and the data requests of `version`, which the frame
 * shows. `onStale` runs when the server has a newer one. Null answers none. */
export function usePageData(
  artifactId: string | null,
  version: number | null = null,
  onStale?: () => void
): PageDataHandler | null {
  const t = useTranslations("chat.hostedPage.dataRequest");
  return useMemo(() => {
    if (artifactId === null) return null;
    // Each queued call of an old version reports it. One reload is enough.
    let reloads = false;
    const target = {
      artifactId,
      version,
      onStale: () => {
        if (reloads) return;
        reloads = true;
        onStale?.();
      },
      describe: (code: PageRequestCode, cause?: PageRequestStopCause) =>
        t(
          cause === undefined
            ? REQUEST_ERROR_KEYS[code]
            : REQUEST_STOP_KEYS[cause]
        ),
    };
    return (request, frameGone) =>
      request.type === "runRequest"
        ? answerPageRequest(target, request, frameGone)
        : answerPageData(artifactId, request);
  }, [artifactId, version, onStale, t]);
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
      // A stop removes every pin of the page.
      if (!hosted) void mutate(SWR_KEYS.pinnedHostedPages);
    },
    [mutate]
  );
}
