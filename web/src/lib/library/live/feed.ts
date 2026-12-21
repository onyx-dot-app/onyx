/** Pure rules of the live file page: no React, no request. */
import { isNotFoundError } from "@/lib/fetcher";
import {
  WHOLE_FILE_KEY,
  type LibraryFeedEntryView,
  type LibraryFileChangeView,
} from "@/lib/library/types";

/** The poll while a version arrived or the person acted in the last minutes. */
export const FEED_POLL_INTERVAL_MS = 1_000;
/** The poll of a page that nobody uses and that gets no versions. */
export const FEED_IDLE_POLL_INTERVAL_MS = 5_000;
export const FEED_IDLE_AFTER_MS = 120_000;
/**
 * How often a followed page reads its file record again. No version comes
 * with a rename, so the feed does not show it.
 */
export const FILE_RECORD_REFRESH_MS = 10_000;

/** The poll interval after `idleMs` with no version and no input. */
export function feedPollIntervalMs(idleMs: number): number {
  return idleMs < FEED_IDLE_AFTER_MS
    ? FEED_POLL_INTERVAL_MS
    : FEED_IDLE_POLL_INTERVAL_MS;
}

/**
 * True for an answer that a poll soon after cannot change: the file is gone
 * or belongs to another user (404). A 401, a 403 or a server error is
 * retried with back-off.
 */
export function isFeedStopError(error: unknown): boolean {
  return isNotFoundError(error);
}

/** What arrived after the version that the page followed. */
export interface LibraryLiveEvent {
  fileId: string;
  /** The newest version that arrived. */
  entry: LibraryFeedEntryView;
  /** The number of versions that arrived with it, itself included. */
  arrived: number;
  /** The version that the page followed when it arrived. */
  seenFrom: number;
}

/**
 * The event for a feed answer about the versions after `after`, or null
 * when the answer has nothing newer. `entries` is oldest first; `skipped`
 * counts the versions that the answer left out.
 */
export function liveEventOf(
  fileId: string,
  after: number,
  entries: readonly LibraryFeedEntryView[],
  skipped: number
): LibraryLiveEvent | null {
  const newer = entries.filter((entry) => entry.version > after);
  const entry = newer.at(-1);
  if (!entry) return null;
  return { fileId, entry, arrived: newer.length + skipped, seenFrom: after };
}

export type LiveView = "none" | "changed" | "newerExists";

/**
 * What the page says about `event` while it shows `shownVersion`: the change
 * line on the version that arrived, a notice on the version that the person
 * stayed on, and nothing on any other version.
 */
export function liveViewOf(
  event: LibraryLiveEvent | null,
  fileId: string,
  shownVersion: number | null
): LiveView {
  if (!event || event.fileId !== fileId || shownVersion === null) return "none";
  if (shownVersion === event.entry.version) return "changed";
  return shownVersion === event.seenFrom ? "newerExists" : "none";
}

export interface ChangeListSummary {
  /** The format gave one change for the whole file, with no detail. */
  wholeFile: boolean;
  /** Changes that the list does not hold (the server caps it). */
  more: number;
}

export function summarizeChanges(
  change: Pick<LibraryFileChangeView, "changes" | "changes_total">
): ChangeListSummary {
  const [first] = change.changes;
  return {
    wholeFile:
      change.changes.length === 1 &&
      first?.key === WHOLE_FILE_KEY &&
      first.before === null &&
      first.after === null,
    more: Math.max(0, change.changes_total - change.changes.length),
  };
}
