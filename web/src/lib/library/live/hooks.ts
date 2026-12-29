"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import useSWR, { useSWRConfig, type SWRConfiguration } from "swr";
import {
  errorHandlingFetcher,
  FetchError,
  retryWithBackoff,
} from "@/lib/fetcher";
import { prefetchChatFilePreview } from "@/lib/filePreview/hooks";
import { markLibraryFileOpenInChat } from "@/lib/library/api";
import { isLibraryItemGone } from "@/lib/library/constants";
import { resolveFilePreviewFormat } from "@/lib/filePreview/format";
import {
  feedPollIntervalMs,
  FILE_RECORD_REFRESH_MS,
  FEED_POLL_INTERVAL_MS,
  isFeedStopError,
  liveEventOf,
  type LibraryLiveEvent,
} from "@/lib/library/live/feed";
import type {
  LibraryFeedEntryView,
  LibraryFileFeedView,
  LibraryFileView,
} from "@/lib/library/types";
import type { PublishedFile } from "@/app/app/services/streamingModels";
import {
  newestVersion as newestListedVersion,
  type ChatArtifactFile,
} from "@/lib/chat/publishedFiles";
import type { ChatFileTab } from "@/lib/chat/rightPanel";
import { SWR_KEYS } from "@/lib/swr-keys";
import { useChatArtifact } from "@/lib/chat/hooks";

const NO_ENTRIES: LibraryFeedEntryView[] = [];

const retryFeed: NonNullable<
  SWRConfiguration<LibraryFileFeedView, Error>["onErrorRetry"]
> = (error, ...rest) => {
  if (!isFeedStopError(error)) retryWithBackoff(error, ...rest);
};

export interface LibraryFeed {
  /** The file's newest version in the last answer; null before one. */
  newestVersion: number | null;
  /** The versions after `after`, oldest first. */
  entries: LibraryFeedEntryView[];
  /** Versions after `after` that `entries` leaves out. */
  skipped: number;
  /** The file is gone, and the poll waits for the person to return. */
  stopped: boolean;
}

const ACTIVITY_EVENTS = ["pointerdown", "keydown", "wheel", "focus"] as const;

/** The time of the person's last input, or of the last change of `resetKey`. */
function useLastActivity(resetKey: string) {
  const lastActive = useRef(0);
  useEffect(() => {
    lastActive.current = Date.now();
  }, [resetKey]);
  useEffect(() => {
    const touch = () => {
      lastActive.current = Date.now();
    };
    for (const name of ACTIVITY_EVENTS)
      window.addEventListener(name, touch, { passive: true });
    return () => {
      for (const name of ACTIVITY_EVENTS)
        window.removeEventListener(name, touch);
    };
  }, []);
  return lastActive;
}

/** While `waiting`, calls `resume` when the page is shown, focused or online. */
function useResumeOnReturn(waiting: boolean, resume: () => void) {
  useEffect(() => {
    if (!waiting) return;
    const onReturn = () => {
      if (!document.hidden) resume();
    };
    window.addEventListener("focus", onReturn);
    window.addEventListener("online", onReturn);
    document.addEventListener("visibilitychange", onReturn);
    return () => {
      window.removeEventListener("focus", onReturn);
      window.removeEventListener("online", onReturn);
      document.removeEventListener("visibilitychange", onReturn);
    };
  }, [waiting, resume]);
}

/**
 * Follows the versions of a file after `after` with a poll of the feed route
 * (`feedPollIntervalMs`). A null argument makes no request. It records no
 * view. The poll pauses while the tab is hidden or offline and backs off
 * after an error. When the file is gone (`isFeedStopError`), it reads the
 * file record again, so the page shows why, and stops until the person
 * returns to the page.
 */
export function useLibraryFeed(
  fileId: string | null,
  after: number | null
): LibraryFeed {
  const { mutate } = useSWRConfig();
  const [stoppedFileId, setStoppedFileId] = useState<string | null>(null);
  const stopped = stoppedFileId !== null && stoppedFileId === fileId;

  // A new `after` is a version that arrived.
  const lastActive = useLastActivity(`${fileId}:${after}`);
  const resume = useCallback(() => setStoppedFileId(null), []);
  useResumeOnReturn(stopped, resume);

  const follows = fileId !== null && after !== null && !stopped;
  const { data } = useSWR<LibraryFileFeedView, Error>(
    follows ? SWR_KEYS.libraryFeed(fileId, after) : null,
    errorHandlingFetcher,
    {
      refreshInterval: () =>
        feedPollIntervalMs(Date.now() - lastActive.current),
      // SWR's default of 2 s would answer every other poll from the last one.
      dedupingInterval: FEED_POLL_INTERVAL_MS / 2,
      onErrorRetry: retryFeed,
      onError: (error) => {
        if (!isFeedStopError(error) || fileId === null) return;
        setStoppedFileId(fileId);
        void mutate(SWR_KEYS.libraryFile(fileId));
      },
    }
  );
  return {
    newestVersion: data?.newest_version ?? null,
    entries: data?.entries ?? NO_ENTRIES,
    skipped: data?.skipped ?? 0,
    stopped,
  };
}

/** The version that the page follows, set when the person navigates. */
interface Baseline {
  /** The file and the `?version` that set it. */
  place: string;
  fileId: string;
  version: number;
  /** False on a version that was not the newest when the person opened it. */
  follows: boolean;
}

interface Arrival {
  event: LibraryLiveEvent;
  /** The `Baseline.place` that the person was on. */
  place: string;
}

export interface LibraryLiveFile {
  /** The last versions that arrived; null before the first and after `dismiss`. */
  event: LibraryLiveEvent | null;
  dismiss: () => void;
}

/**
 * Keeps an open file page on the newest version. `requestedVersion` is the
 * `?version` of the URL (null: the newest). The page follows the version on
 * screen when the person opened it, only if it was the newest.
 *
 * The baseline moves only when versions arrive or the person navigates, so
 * a read of the file record that sees a new version first (a focus
 * revalidation, the person's own upload) does not hide the event. On an
 * event, the content of the new version starts to load at once, the file
 * record is read again without recording a view, and the versions list is
 * read again. While it follows, it also reads the file record each
 * FILE_RECORD_REFRESH_MS, for a rename or a delete.
 */
export function useLibraryLiveFile(
  file: LibraryFileView | undefined,
  requestedVersion: number | null
): LibraryLiveFile {
  const { cache, mutate } = useSWRConfig();
  const [arrival, setArrival] = useState<Arrival | null>(null);
  const [baseline, setBaseline] = useState<Baseline | null>(null);

  const place = file ? `${file.id}:${requestedVersion ?? "newest"}` : null;
  if (file && place !== null && baseline?.place !== place) {
    const version = requestedVersion ?? file.newest_version;
    setBaseline({
      place,
      fileId: file.id,
      version,
      follows: version === file.newest_version,
    });
  }

  const current = baseline !== null && baseline.place === place;
  const follows =
    current &&
    file !== undefined &&
    baseline.follows &&
    (requestedVersion === null || requestedVersion === baseline.version);
  const feed = useLibraryFeed(
    follows ? baseline.fileId : null,
    follows ? baseline.version : null
  );

  // One read at a time, so each answer is written, however slow. A call
  // during a read asks for one more after it, of the file that it names.
  const reading = useRef(false);
  const nextRead = useRef<string | null>(null);
  const readFileRecord = useCallback(
    async (requestedId: string) => {
      nextRead.current = requestedId;
      if (reading.current) return;
      reading.current = true;
      while (nextRead.current !== null) {
        const fileId: string = nextRead.current;
        nextRead.current = null;
        const key = SWR_KEYS.libraryFile(fileId);
        const before = cache.get(key)?.data;
        try {
          const fresh = await errorHandlingFetcher<LibraryFileView>(key);
          // SWR wrote another answer first, which can be newer than this one.
          if (cache.get(key)?.data !== before) nextRead.current ??= fileId;
          else await mutate(key, fresh, { revalidate: false });
        } catch (error) {
          // The page's own read shows a file that is gone or hidden. Another
          // failure keeps the page as it is.
          if (isLibraryItemGone(error)) void mutate(key);
        }
      }
      reading.current = false;
    },
    [cache, mutate]
  );

  const followedId = follows && !feed.stopped ? baseline.fileId : null;
  useEffect(() => {
    if (followedId === null) return;
    const timer = window.setInterval(() => {
      if (!document.hidden && !reading.current) void readFileRecord(followedId);
    }, FILE_RECORD_REFRESH_MS);
    return () => window.clearInterval(timer);
  }, [followedId, readFileRecord]);

  // The bytes of a new version load with the record read, not after it.
  // Word and PowerPoint files load through their own views.
  const previewName =
    file &&
    resolveFilePreviewFormat(file.name, file.mime_type).kind !== "office"
      ? file.name
      : null;

  const { entries, skipped, newestVersion } = feed;
  // The newest version, below the baseline, that the record was read for.
  const readForNewest = useRef<number | null>(null);
  useEffect(() => {
    if (!follows || !baseline) return;
    const arrived = liveEventOf(
      baseline.fileId,
      baseline.version,
      entries,
      skipped
    );
    if (arrived) {
      if (previewName !== null)
        prefetchChatFilePreview(arrived.entry.file_id, previewName);
      setArrival({ event: arrived, place: baseline.place });
      setBaseline({ ...baseline, version: arrived.entry.version });
    } else if (
      newestVersion !== null &&
      newestVersion < baseline.version &&
      readForNewest.current !== newestVersion
    ) {
      // The newest version went away (its stored file is missing). The
      // baseline stays: a later save gets a higher number.
      readForNewest.current = newestVersion;
    } else return;
    void readFileRecord(baseline.fileId);
    void mutate(SWR_KEYS.libraryVersions(baseline.fileId));
  }, [
    follows,
    baseline,
    entries,
    skipped,
    newestVersion,
    previewName,
    readFileRecord,
    mutate,
  ]);

  const dismiss = useCallback(() => setArrival(null), []);
  // The person who opens the earlier version later did not stay on it.
  const openedEarlier =
    arrival !== null &&
    arrival.place !== place &&
    arrival.event.seenFrom === requestedVersion;
  return { event: openedEarlier ? null : (arrival?.event ?? null), dismiss };
}

/**
 * The newest version of the Library file `shown`, once a version newer than
 * `shown` is saved, for example by another chat; else null. Null `shown`
 * watches nothing, and so does a file that only its chat holds: the feed
 * route does not serve it, and only its chat saves its versions.
 */
function useNewerLibraryVersion(
  shown: PublishedFile | null
): ChatArtifactFile | null {
  const shownId = shown?.artifact_id ?? null;
  const inLibrary = Boolean(
    useChatArtifact(shownId, null, { cachedFirst: true }).data?.library
  );
  const artifactId = inLibrary ? shownId : null;
  const version = shown?.version ?? null;
  const { newestVersion } = useLibraryFeed(artifactId, version);
  const newer =
    artifactId !== null &&
    version !== null &&
    newestVersion !== null &&
    newestVersion > version;
  const { data } = useChatArtifact(
    newer ? artifactId : null,
    newer ? newestVersion : null
  );
  return newer ? (data ?? null) : null;
}

/**
 * Tells the server that the chat's panel shows a Library file, so the
 * chat's next turns name it to the model. Once per chat and file.
 */
function useLibraryFileOpenInChat(
  sessionId: string | null,
  artifactId: string | null
): void {
  const told = useRef(new Set<string>());
  useEffect(() => {
    if (sessionId === null || artifactId === null) return;
    const url = SWR_KEYS.chatLibraryFile(sessionId, artifactId);
    if (told.current.has(url)) return;
    told.current.add(url);
    // A file of another user is not the chat's: the server says 404, and
    // asking again changes nothing. Only a failed request tries again.
    markLibraryFileOpenInChat(sessionId, artifactId).catch((error) => {
      if (!(error instanceof FetchError)) told.current.delete(url);
    });
  }, [sessionId, artifactId]);
}

/**
 * The Library side of the chat panel's shown file tab: tells the server that
 * the chat shows the file, and returns the file's newer Library version that
 * an unpinned tab follows; else null. Null `tab` follows nothing.
 */
export function useFollowedLibraryFile(
  tab: ChatFileTab | null,
  files: PublishedFile[],
  sessionId: string | null
): ChatArtifactFile | null {
  useLibraryFileOpenInChat(sessionId, tab?.file.artifact_id ?? null);
  return useNewerLibraryVersion(
    tab && !tab.pinned ? newestListedVersion(tab.file, files) : null
  );
}
