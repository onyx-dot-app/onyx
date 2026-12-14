import { renderHook } from "@tests/setup/test-utils";
import { useMentionableLibraryFiles } from "@/lib/library/hooks";
import type { LibraryFileSnapshot } from "@onyx-ai/shared/api";

function file(id: string): LibraryFileSnapshot {
  return { id, name: `${id}.md` } as LibraryFileSnapshot;
}

// By URL: the page that each Library request returns.
const pages: Record<string, LibraryFileSnapshot[]> = {};
const requested: string[] = [];

jest.mock("swr", () => ({
  ...jest.requireActual<typeof import("swr")>("swr"),
  __esModule: true,
  default: (key: string | null) => {
    if (key !== null) requested.push(key);
    return {
      data: key === null ? undefined : { items: pages[key] ?? [] },
      error: undefined,
      isLoading: false,
      mutate: jest.fn(),
    };
  },
}));

beforeEach(() => {
  requested.length = 0;
  for (const key of Object.keys(pages)) delete pages[key];
});

describe("useMentionableLibraryFiles", () => {
  it("offers the chat's own files first, then matches, then the newest", () => {
    pages["/api/library/recent?sort=recent&q=pl&chat_id=chat-1"] = [
      file("mine"),
    ];
    pages["/api/library/recent?sort=recent&q=pl"] = [
      file("match"),
      file("mine"),
    ];
    pages["/api/library/recent?sort=recent"] = [file("newest"), file("match")];

    const { result } = renderHook(() =>
      useMentionableLibraryFiles(true, "pl", "chat-1")
    );

    expect(result.current.map((f) => f.id)).toEqual([
      "mine",
      "match",
      "newest",
    ]);
  });

  it("asks for no chat's files outside a chat, and for nothing until `@`", () => {
    renderHook(() => useMentionableLibraryFiles(true, "", null));
    expect(requested).toEqual(["/api/library/recent?sort=recent"]);

    requested.length = 0;
    renderHook(() => useMentionableLibraryFiles(false, "", "chat-1"));
    expect(requested).toEqual([]);
  });
});
