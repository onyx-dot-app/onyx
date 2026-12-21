/**
 * @jest-environment jsdom
 */
import { mutate } from "swr";
import { deleteLibraryItems, revalidateLibrary } from "@/lib/library/api";

jest.mock("swr", () => ({ mutate: jest.fn(async () => []) }));
const mockMutate = mutate as unknown as jest.Mock;

describe("deleteLibraryItems", () => {
  it("gives the files that the delete took, also inside a folder", async () => {
    const fetchMock = jest.fn(
      async () =>
        new Response(JSON.stringify({ file_ids: ["inside-1", "inside-2"] }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        })
    );
    global.fetch = fetchMock as unknown as typeof fetch;

    const ids = await deleteLibraryItems([{ kind: "folder", id: "plans" }]);

    expect(ids).toEqual(["inside-1", "inside-2"]);
    expect(fetchMock).toHaveBeenCalledWith(
      "/api/library/delete",
      expect.objectContaining({ method: "POST" })
    );
  });
});

describe("revalidateLibrary", () => {
  const FILE = (id: string) => `/api/library/files/${id}`;
  const LIST = "/api/library/folders/root/children?page=1";

  beforeEach(() => mockMutate.mockClear());

  /** The key filter of the call that reads again. */
  function readsAgain(): (key: unknown) => boolean {
    return mockMutate.mock.calls.at(-1)?.[0];
  }

  it("drops a deleted file's reads, its versions and feed too", async () => {
    await revalidateLibrary([], { goneFileIds: ["gone"] });

    const [dropKeys, data, options] = mockMutate.mock.calls[0] ?? [];
    expect(data).toBeUndefined();
    expect(options).toEqual({ revalidate: false });
    for (const key of [
      FILE("gone"),
      `${FILE("gone")}/versions`,
      `${FILE("gone")}/feed?after=3`,
    ]) {
      expect(dropKeys(key)).toBe(true);
      expect(readsAgain()(key)).toBe(false);
    }
    expect(dropKeys(FILE("gone-not"))).toBe(false);
    expect(readsAgain()(LIST)).toBe(true);
  });

  it("reads every cached file again after a folder change", async () => {
    await revalidateLibrary([]);
    expect(readsAgain()(FILE("other"))).toBe(false);

    await revalidateLibrary([], { allFiles: true });
    expect(readsAgain()(FILE("other"))).toBe(true);
  });

  it("reads a chat file card's artifact again for a touched or gone file", async () => {
    const ARTIFACT = (id: string) => `/api/chat/artifacts/${id}`;
    await revalidateLibrary(["renamed"], { goneFileIds: ["gone"] });
    expect(readsAgain()(ARTIFACT("renamed"))).toBe(true);
    expect(readsAgain()(`${ARTIFACT("renamed")}?version=2`)).toBe(true);
    expect(readsAgain()(ARTIFACT("gone"))).toBe(true);
    expect(readsAgain()(ARTIFACT("other"))).toBe(false);

    await revalidateLibrary([], { allFiles: true });
    expect(readsAgain()(ARTIFACT("other"))).toBe(true);
  });
});
