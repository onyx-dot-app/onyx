import { FetchError } from "@/lib/fetcher";
import {
  isFeedStopError,
  liveEventOf,
  liveViewOf,
  summarizeChanges,
} from "@/lib/library/live/feed";
import { feedEntry, LIVE_FILE_ID } from "@/lib/library/live/testUtils";
import type { UnitChange } from "@/lib/library/types";

const UNIT: UnitChange = {
  kind: "added",
  key: "lines:2+1",
  anchor: null,
  label: null,
  before: null,
  after: "text",
};

function fetchError(status: number, code?: string): FetchError {
  return new FetchError("no", status, code ? { error_code: code } : null);
}

describe("isFeedStopError", () => {
  it("stops on a 404", () => {
    expect(isFeedStopError(fetchError(404, "NOT_FOUND"))).toBe(true);
  });

  it.each([
    [401, undefined],
    [402, undefined],
    [403, undefined],
    [403, "INSUFFICIENT_PERMISSIONS"],
    [403, "UNAUTHORIZED"],
    [403, "FEATURE_DISABLED"],
    [409, undefined],
    [429, undefined],
    [500, undefined],
    [503, undefined],
  ])("goes on after a %d %s", (status, code) => {
    expect(isFeedStopError(fetchError(status, code))).toBe(false);
  });

  it("goes on after a network error", () => {
    expect(isFeedStopError(new TypeError("offline"))).toBe(false);
  });
});

describe("liveEventOf", () => {
  it("gives no event for an answer with nothing newer", () => {
    expect(liveEventOf(LIVE_FILE_ID, 3, [], 0)).toBeNull();
    expect(liveEventOf(LIVE_FILE_ID, 3, [feedEntry(3)], 0)).toBeNull();
  });

  it("gives the newest entry and counts each version that arrived", () => {
    const event = liveEventOf(
      LIVE_FILE_ID,
      3,
      [feedEntry(5), feedEntry(6), feedEntry(7)],
      2
    );
    expect(event?.entry.version).toBe(7);
    expect(event?.arrived).toBe(5);
    expect(event?.seenFrom).toBe(3);
    expect(event?.fileId).toBe(LIVE_FILE_ID);
  });
});

describe("liveViewOf", () => {
  const event = liveEventOf(LIVE_FILE_ID, 3, [feedEntry(4)], 0);

  it("shows the change line on the version that arrived", () => {
    expect(liveViewOf(event, LIVE_FILE_ID, 4)).toBe("changed");
  });

  it("shows only a notice on the version that the person stayed on", () => {
    expect(liveViewOf(event, LIVE_FILE_ID, 3)).toBe("newerExists");
  });

  it("shows nothing on another version, another file or no version", () => {
    expect(liveViewOf(event, LIVE_FILE_ID, 1)).toBe("none");
    expect(liveViewOf(event, "other-file", 4)).toBe("none");
    expect(liveViewOf(event, LIVE_FILE_ID, null)).toBe("none");
    expect(liveViewOf(null, LIVE_FILE_ID, 4)).toBe("none");
  });
});

describe("summarizeChanges", () => {
  it("counts the changes that the cap left out", () => {
    expect(
      summarizeChanges({ changes: [UNIT, UNIT], changes_total: 9 })
    ).toEqual({ wholeFile: false, more: 7 });
  });

  it("knows the one change of a whole file", () => {
    const whole: UnitChange = {
      ...UNIT,
      kind: "changed",
      key: "file",
      after: null,
    };
    expect(summarizeChanges({ changes: [whole], changes_total: 1 })).toEqual({
      wholeFile: true,
      more: 0,
    });
  });

  it("never gives a negative count", () => {
    expect(summarizeChanges({ changes: [UNIT], changes_total: 0 }).more).toBe(
      0
    );
  });
});
