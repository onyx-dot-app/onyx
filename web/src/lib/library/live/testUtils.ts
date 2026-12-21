import type {
  LibraryFeedEntryView,
  LibraryFileFeedView,
  LibraryFileView,
} from "@/lib/library/types";
import { DEFAULT_SETTINGS } from "@/lib/settings/hooks";
import { SWR_KEYS } from "@/lib/swr-keys";

export const LIVE_FILE_ID = "0b8f1c2e-5d4a-4c1b-9a7e-3f2d1c0b9a8e";
export const ANA = { id: "u2", email: "ana@example.com", name: "Ana" };

export const LIVE_FILE: LibraryFileView = {
  id: LIVE_FILE_ID,
  name: "Plan.md",
  folder_id: "root-1",
  newest_version: 3,
  file_id: "blob-3",
  size: 30,
  mime_type: "text/markdown",
  updated_at: "2026-11-01T12:00:00Z",
  searchable: true,
  breadcrumb: [{ id: "root-1", name: "My files" }],
  origin_chat_id: null,
  origin_chat_owned: false,
};

/** A version that Onyx saved for Ana, with one changed unit. */
export function feedEntry(
  version: number,
  overrides: Partial<LibraryFeedEntryView> = {}
): LibraryFeedEntryView {
  return {
    version,
    file_id: `blob-${version}`,
    size: version * 10,
    created_at: `2026-11-0${version}T12:00:00Z`,
    made_by_onyx: true,
    created_by: null,
    on_behalf_of: ANA,
    restored_from_version: null,
    change: {
      status: "SAVED",
      base_version: version - 1,
      merged_over_version: null,
      format_name: "markdown",
      purpose: `Purpose of v${version}`,
      changes: [
        {
          kind: "changed",
          key: "lines:1+1",
          anchor: null,
          label: "Line 1",
          before: "old",
          after: "new",
        },
      ],
      changes_total: 1,
    },
    ...overrides,
  };
}

/** `after`: the version that the poll named, the newest with no entries. */
export function feedAnswer(
  entries: LibraryFeedEntryView[],
  skipped = 0,
  after = LIVE_FILE.newest_version
): LibraryFileFeedView {
  return {
    newest_version: entries.at(-1)?.version ?? after,
    skipped,
    entries,
  };
}

/** SWR fallback with the default settings. */
export function settingsFallback() {
  return {
    [SWR_KEYS.settings]: {
      ...DEFAULT_SETTINGS,
      ee_features_enabled: false,
    },
  };
}

/** `hang`: the request never settles. */
type Answer = { status?: number; body: unknown; hang?: boolean };

const unexpectedRequests: string[] = [];

// A request that a test does not expect fails that test after it ends.
afterEach(() => {
  const unexpected = unexpectedRequests.splice(0);
  if (unexpected.length > 0)
    throw new Error(`Unexpected requests in test: ${unexpected.join(", ")}`);
});

/**
 * Mocks `fetch` by path and returns the requested paths. `answer` returns
 * undefined for a request that the test does not expect: the test then
 * fails, and each later request never settles, so a loop of requests stops
 * at once and the test does not hang.
 */
export function mockFetchByPath(
  answer: (path: string) => Answer | undefined
): string[] {
  const requested: string[] = [];
  jest.spyOn(global, "fetch").mockImplementation(async (input) => {
    const path = String(input);
    requested.push(path);
    const found = unexpectedRequests.length === 0 ? answer(path) : undefined;
    if (!found) {
      unexpectedRequests.push(path);
      return new Promise<Response>(() => {});
    }
    if (found.hang) return new Promise<Response>(() => {});
    return new Response(JSON.stringify(found.body), {
      status: found.status ?? 200,
      headers: { "Content-Type": "application/json" },
    });
  });
  return requested;
}

/** The current user of the tests, for `jest.mock("@/providers/UserProvider")`. */
export const VIEWER = { id: "u1", email: "owner@example.com" };
