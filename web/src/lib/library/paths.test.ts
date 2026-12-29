import {
  isLibraryListPage,
  libraryViewOf,
  parseLibraryItemPath,
} from "@/lib/library/paths";

const ID = "0b6f1c3e-2a4d-4e5f-9a8b-7c6d5e4f3a2b";

test("reads the file or folder of a Library page", () => {
  expect(parseLibraryItemPath(`/app/library/files/${ID}`)).toEqual({
    kind: "file",
    id: ID,
  });
  expect(parseLibraryItemPath(`/app/library/folders/${ID}/`)).toEqual({
    kind: "folder",
    id: ID,
  });
  // The path of the not-found page.
  expect(parseLibraryItemPath(`/app/library/folders/${ID}/x`)).toBeNull();
  expect(parseLibraryItemPath("/app/library/files/not-an-id")).toBeNull();
  expect(parseLibraryItemPath("/app/library/all")).toBeNull();
});

test("reads the sidebar view of a Library page", () => {
  expect(libraryViewOf("/app/library")).toBe("all");
  expect(libraryViewOf("/app/library/my-files")).toBe("myFiles");
  expect(libraryViewOf(`/app/library/folders/${ID}`)).toBe("myFiles");
  expect(libraryViewOf("/app/library-other")).toBeNull();
  expect(libraryViewOf("/app")).toBeNull();
});

describe("isLibraryListPage", () => {
  it("takes the Library list pages and folder pages", () => {
    expect(isLibraryListPage("/app/library")).toBe(true);
    expect(isLibraryListPage("/app/library/my-files")).toBe(true);
    expect(
      isLibraryListPage(
        "/app/library/folders/5758652d-a49e-4ce8-bfeb-f78003e52afd"
      )
    ).toBe(true);
  });

  it("refuses a path that shows the not-found page", () => {
    expect(isLibraryListPage("/app/library/nope")).toBe(false);
    expect(
      isLibraryListPage(
        "/app/library/file/5758652d-a49e-4ce8-bfeb-f78003e52afd"
      )
    ).toBe(false);
    expect(isLibraryListPage("/app/library/folders/not-an-id")).toBe(false);
  });
});
