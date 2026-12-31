import { useCallback, useEffect, useMemo, useState } from "react";
import { useTranslations } from "next-intl";
import useSWR, { useSWRConfig } from "swr";
import useSWRInfinite from "swr/infinite";
import type {
  EditableHostedPage,
  HostedPageRole,
  HostedPageSearchResponse,
  HostedPageSearchResult,
  HostedPageState,
  PageRequestStopCause,
  PinnedHostedPage,
} from "@onyx-ai/shared/api";
import { useDebouncedValue } from "@opal/hooks";
import { errorHandlingFetcher, FetchError } from "@/lib/fetcher";
import { answerPageData, type PageDataHandler } from "@/lib/hostedPages/data";
import {
  answerPageRequest,
  askBeforeFirstRequest,
  type PageRequestCode,
  type PageRequestsAsk,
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

/** The hosted pages that the user pinned and can open.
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
  page: Omit<PinnedHostedPage, "pinned_at">,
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
            const pin = { ...page, pinned_at: new Date().toISOString() };
            return pinned ? [...others, pin] : others;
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
  action_unavailable: "error.stopped.actionUnavailable",
  not_a_read: "error.stopped.notARead",
  no_access: "error.stopped.noAccess",
  policy: "error.stopped.policy",
  not_connected: "error.stopped.notConnected",
  definition_changed: "error.stopped.definitionChanged",
  turned_off: "error.stopped.turnedOff",
  not_approved: "error.stopped.notApproved",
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
 * shows. The requests run on the user's own login, so before the first one
 * of a frame, `showAsk` gets the question that `PageRequestsAccessModal`
 * asks, and the frame's calls wait for its end. `onStale` runs when the
 * server has a newer version. Null answers none. */
export function usePageData(
  artifactId: string | null,
  version: number | null,
  showAsk: (ask: PageRequestsAsk | null) => void,
  onStale?: () => void
): PageDataHandler | null {
  const t = useTranslations("chat.hostedPage.dataRequest");
  return useMemo(() => {
    if (artifactId === null) return null;
    // One question for each frame: a page that loads again asks again.
    const asked = new WeakMap<AbortSignal, Promise<void>>();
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
    return (request, frameGone) => {
      if (request.type !== "runRequest")
        return answerPageData(artifactId, request);
      // With no version, no call runs, so there is nothing to ask.
      if (version === null)
        return answerPageRequest(target, request, frameGone);
      const ask =
        asked.get(frameGone) ??
        askBeforeFirstRequest(artifactId, frameGone, showAsk);
      asked.set(frameGone, ask);
      return ask.then(() => answerPageRequest(target, request, frameGone));
    };
  }, [artifactId, version, showAsk, onStale, t]);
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

const SEARCH_PAGE_SIZE = 20;
const SEARCH_DEBOUNCE_MS = 300;

interface HostedPageSearch {
  /** The pages found so far, latest change first. */
  results: HostedPageSearchResult[];
  isLoading: boolean;
  hasMore: boolean;
  /** The ref of the element after the last row. The next results load when
   * it scrolls into view. */
  sentinelRef: (sentinel: HTMLDivElement | null) => void;
}

/** The hosted pages that the user owns or has a share of, whose title or
 * file name has `searchQuery`, or the most recent ones for no query. It
 * reads nothing and finds nothing while `enabled` is false or hosted pages
 * are off. */
export function useHostedPageSearch(
  searchQuery: string,
  enabled: boolean
): HostedPageSearch {
  const settings = useSettings();
  const active = enabled && (settings.hosted_pages_enabled ?? false);
  const query = useDebouncedValue(searchQuery.trim(), SEARCH_DEBOUNCE_MS);
  const [sentinel, sentinelRef] = useState<HTMLDivElement | null>(null);

  const { data, setSize, isValidating } =
    useSWRInfinite<HostedPageSearchResponse>(
      (index: number, previous: HostedPageSearchResponse | null) => {
        if (!active || previous?.has_more === false) return null;
        const params = new URLSearchParams({
          page: String(index + 1),
          page_size: String(SEARCH_PAGE_SIZE),
        });
        if (query) params.set("query", query);
        return `${SWR_KEYS.hostedPageSearch}?${params.toString()}`;
      },
      errorHandlingFetcher,
      {
        revalidateOnFocus: false,
        revalidateFirstPage: false,
        shouldRetryOnError: false,
        keepPreviousData: true,
      }
    );

  const hasMore = active && (data?.at(-1)?.has_more ?? false);
  useEffect(() => {
    if (!sentinel || !hasMore || isValidating) return;
    const observer = new IntersectionObserver(
      ([entry]) => {
        if (entry?.isIntersecting) void setSize((size) => size + 1);
      },
      { rootMargin: "100px" }
    );
    observer.observe(sentinel);
    return () => observer.disconnect();
  }, [sentinel, hasMore, isValidating, setSize]);

  const results = useMemo(() => {
    // A hosted page that changes between two reads moves to the front, so
    // the next read can repeat a row.
    const pages = new Map<string, HostedPageSearchResult>();
    for (const response of active ? (data ?? []) : [])
      for (const page of response.pages) pages.set(page.artifact_id, page);
    return [...pages.values()];
  }, [active, data]);

  return { results, isLoading: active && isValidating, hasMore, sentinelRef };
}
