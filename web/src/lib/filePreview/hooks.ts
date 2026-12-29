import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import useSWR, { useSWRConfig } from "swr";
import { SWR_KEYS } from "@/lib/swr-keys";
import { buildImgUrl } from "@/app/app/components/files/images/utils";
import {
  convertChatFilePreview,
  loadChatFilePreview,
  type ChatFilePreviewData,
  type ChatFilePreviewOptions,
} from "@/lib/filePreview/loadChatFilePreview";

interface PrefetchedPreview {
  displayName: string;
  load: Promise<ChatFilePreviewData>;
  download: AbortController;
}

// Few: a live page keeps only the newest version it was told of.
const MAX_PREFETCHED = 2;
const prefetched = new Map<string, PrefetchedPreview>();

/**
 * Starts the load of a chat file before its preview mounts. The next
 * `useChatFilePreview` for the file takes the load, so the bytes download
 * once. The preview's SWR cache is scoped (`FilePreviewScope`), so a write
 * from outside it does not reach the preview.
 */
export function prefetchChatFilePreview(
  fileId: string,
  displayName: string
): void {
  if (prefetched.get(fileId)?.displayName === displayName) return;
  const download = new AbortController();
  const load = loadChatFilePreview(fileId, displayName, download.signal);
  // A failed prefetch is dropped; the preview then loads again.
  load.catch(() => {
    if (prefetched.get(fileId)?.load === load) prefetched.delete(fileId);
  });
  prefetched.get(fileId)?.download.abort();
  prefetched.delete(fileId);
  prefetched.set(fileId, { displayName, load, download });
  for (const [oldId, old] of prefetched) {
    if (prefetched.size <= MAX_PREFETCHED) break;
    prefetched.delete(oldId);
    old.download.abort();
  }
}

function takePrefetched(
  fileId: string,
  displayName: string
): PrefetchedPreview | null {
  const entry = prefetched.get(fileId);
  if (!entry || entry.displayName !== displayName) return null;
  prefetched.delete(fileId);
  return entry;
}

/** A preview's cached data, with the file it is of. */
interface LoadedPreview {
  fileId: string;
  data: ChatFilePreviewData;
}

export interface ChatFilePreviewState {
  data: ChatFilePreviewData | undefined;
  error: Error | undefined;
  // True until the first load ends, and again while a retry runs
  isLoading: boolean;
  /** The file that `data` is of, which can be the previous file. */
  url: string;
  /** The previous file's `data` stays while a new file loads. */
  keepPrevious: boolean;
  retry: () => void;
  /**
   * For `notReady`: the server converts the file now and the preview shows
   * its PDF. Rejects when the conversion fails; the data stays.
   */
  convert: () => Promise<void>;
}

/** The part of a preview's SWR key that its options change. */
function optionsKey({
  office = "pdf",
  autoConvert = true,
}: ChatFilePreviewOptions) {
  return office === "pdf" && autoConvert
    ? undefined
    : `${office}:${autoConvert}`;
}

export interface UseChatFilePreviewOptions extends ChatFilePreviewOptions {
  /**
   * While a new `fileId` loads, `data` stays the previous file's, so the old
   * preview stays on screen; `isLoading` is true meanwhile.
   */
  keepPreviousData?: boolean;
}

/**
 * Loads a chat file for its preview. The caller scopes the SWR cache to the
 * preview (`FilePreviewScope`), so its bytes go when the preview closes, and
 * a download or conversion still running stops. A chat file never changes,
 * so the data is not revalidated; a failed load loads again on `retry`.
 * `options` also picks how a Word or PowerPoint file loads
 * (`ChatFilePreviewOptions`).
 */
export function useChatFilePreview(
  fileId: string,
  displayName: string,
  { keepPreviousData = false, ...options }: UseChatFilePreviewOptions = {}
): ChatFilePreviewState {
  const variant = optionsKey(options);
  const key = SWR_KEYS.chatFilePreview(fileId, variant);
  const { mutate: mutateCache } = useSWRConfig();
  const download = useRef<AbortController | null>(null);
  const pendingAbort = useRef<ReturnType<typeof setTimeout>>(undefined);
  useEffect(() => {
    clearTimeout(pendingAbort.current);
    // Strict Mode mounts again at once, before the timer runs
    return () => {
      pendingAbort.current = setTimeout(() => download.current?.abort());
    };
  }, []);
  // The newest request replaces an older one that can still run, as with
  // `keepPreviousData` while the file changes.
  const startDownload = useCallback((next: AbortController) => {
    download.current?.abort();
    download.current = next;
    return next.signal;
  }, []);
  const {
    data: loaded,
    error,
    isLoading,
    mutate,
  } = useSWR<LoadedPreview, Error>(
    key,
    async () => {
      const started =
        variant === undefined ? takePrefetched(fileId, displayName) : null;
      const signal = startDownload(started?.download ?? new AbortController());
      const data = await (started?.load ??
        loadChatFilePreview(fileId, displayName, signal, options));
      return { fileId, data };
    },
    {
      revalidateOnFocus: false,
      revalidateOnReconnect: false,
      revalidateIfStale: false,
      shouldRetryOnError: false,
      keepPreviousData,
    }
  );
  const data = loaded?.data;
  // A failed load shows its own card, not the previous file.
  const shownFileId = error && !isLoading ? fileId : loaded?.fileId;
  return useMemo(
    () => ({
      data,
      error,
      isLoading,
      url: buildImgUrl(shownFileId ?? fileId),
      keepPrevious: keepPreviousData,
      retry: () => void mutate(),
      convert: async () => {
        const converted = await convertChatFilePreview(
          fileId,
          displayName,
          startDownload(new AbortController())
        );
        // The hook can show another file by now, so not its own `mutate`.
        await mutateCache<LoadedPreview>(
          key,
          { fileId, data: converted },
          { revalidate: false }
        );
      },
    }),
    [
      data,
      error,
      isLoading,
      fileId,
      shownFileId,
      displayName,
      keepPreviousData,
      key,
      mutate,
      mutateCache,
      startDownload,
    ]
  );
}

// A paged preview narrower than this starts without its thumbnails, so a
// phone's page keeps its width
const THUMBNAILS_MIN_PREVIEW_WIDTH = 480;

/**
 * The width of a paged preview, which holds its thumbnail column and its
 * page, and whether the column shows: the user's toggle, else whether the
 * preview is at least THUMBNAILS_MIN_PREVIEW_WIDTH wide. Until the user
 * toggles, it follows the width, as on a rotation. Put `observePreview` on
 * the element that holds the column and the page. It measures that element
 * when it mounts, before the first paint, so a narrow preview never shows the
 * column. A width of 0 means not measured: a preview that mounts in a hidden
 * tab has no width until it shows, and a hidden tab keeps its last width.
 */
export function useThumbnailColumn() {
  const [choice, setChoice] = useState<boolean | null>(null);
  const [previewWidth, setPreviewWidth] = useState(0);
  const observePreview = useCallback((preview: HTMLDivElement | null) => {
    if (!preview) return;
    const mounted = preview.clientWidth;
    if (mounted > 0) setPreviewWidth(mounted);
    const observer = new ResizeObserver(([entry]) => {
      if (entry && entry.contentRect.width > 0)
        setPreviewWidth(entry.contentRect.width);
    });
    // oxlint-disable-next-line react-doctor/effect-needs-cleanup -- React calls this ref's returned disposer on detachment.
    observer.observe(preview);
    return () => observer.disconnect();
  }, []);
  const show =
    choice ??
    (previewWidth === 0 || previewWidth >= THUMBNAILS_MIN_PREVIEW_WIDTH);
  return {
    observePreview,
    previewWidth,
    show,
    toggle: () => setChoice(!show),
  };
}

/**
 * The width to draw a PDF thumbnail's page at: its box's content width, in
 * whole pixels, which leaves out the column's scrollbar and the card's border
 * and padding. Every box in a column has the same width, so put `observeBox`
 * on one box only. A width of 0 means not measured; a hidden column keeps its
 * last width.
 */
export function useThumbnailWidth() {
  const [width, setWidth] = useState(0);
  const observeBox = useCallback((box: HTMLDivElement | null) => {
    if (!box) return;
    const observer = new ResizeObserver(([entry]) => {
      const measured = Math.floor(entry?.contentRect.width ?? 0);
      if (measured > 0) setWidth(measured);
    });
    // oxlint-disable-next-line react-doctor/effect-needs-cleanup -- React calls this ref's returned disposer on detachment.
    observer.observe(box);
    return () => observer.disconnect();
  }, []);
  return { width, observeBox };
}
