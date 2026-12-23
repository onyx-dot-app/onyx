/**
 * @jest-environment jsdom
 */
import {
  closeFileTab,
  EMPTY_LIBRARY_TABS,
  getLibraryTabs,
  LIBRARY_TABS_MAX,
  nameFileTab,
  openFileTab,
  parseLibraryTabs,
  resetLibraryTabsStore,
  selectLibraryTabsUser,
  updateLibraryTabs,
  type LibraryTabsState,
} from "@/lib/library/tabs";

const url = (id: string) => `/app/library/files/${id}`;

function withTabs(...ids: string[]): LibraryTabsState {
  return ids.reduce<LibraryTabsState>(
    (state, id) => openFileTab(state, { id, url: url(id) }, null),
    EMPTY_LIBRARY_TABS
  );
}

const ids = (state: LibraryTabsState) => state.tabs.map((tab) => tab.id);

describe("openFileTab", () => {
  it("appends from the Library tab and inserts after the active file", () => {
    const state = withTabs("a", "b", "c");
    expect(ids(state)).toEqual(["a", "b", "c"]);
    const next = openFileTab(state, { id: "d", url: url("d") }, "a");
    expect(ids(next)).toEqual(["a", "d", "b", "c"]);
  });

  it("updates an open tab's URL in place", () => {
    const state = withTabs("a", "b");
    const next = openFileTab(
      state,
      { id: "a", url: `${url("a")}?version=2` },
      "b"
    );
    expect(ids(next)).toEqual(["a", "b"]);
    expect(next.tabs[0]?.url).toBe(`${url("a")}?version=2`);
  });

  it("keeps the most recent tab first in the history", () => {
    const state = withTabs("a", "b", "c");
    expect(state.history).toEqual(["c", "b", "a"]);
    const next = openFileTab(state, { id: "a", url: url("a") }, "c");
    expect(next.history).toEqual(["a", "c", "b"]);
    expect(openFileTab(next, { id: "a", url: url("a") }, "a")).toBe(next);
  });

  it("closes the least recently used other tab past the cap", () => {
    const many = Array.from({ length: LIBRARY_TABS_MAX }, (_, i) => `f${i}`);
    const state = withTabs(...many);
    const next = openFileTab(state, { id: "new", url: url("new") }, null);
    expect(next.tabs).toHaveLength(LIBRARY_TABS_MAX);
    expect(ids(next)).not.toContain("f0");
    expect(ids(next)).toContain("new");
  });
});

describe("closeFileTab", () => {
  const state = withTabs("a", "b", "c");
  const home = "/app/library";

  it("goes to the right neighbor, then the left, then the Library", () => {
    expect(closeFileTab(state, "b", "b", home).next).toBe(url("c"));
    expect(closeFileTab(state, "c", "c", home).next).toBe(url("b"));
    expect(closeFileTab(withTabs("a"), "a", "a", home).next).toBe(
      "/app/library"
    );
  });

  it("stays put when the closed tab is not active", () => {
    const result = closeFileTab(state, "a", "c", home);
    expect(result.next).toBeNull();
    expect(ids(result.state)).toEqual(["b", "c"]);
  });
});

describe("parseLibraryTabs", () => {
  it("drops malformed tabs and URLs outside the Library", () => {
    const parsed = parseLibraryTabs(
      JSON.stringify({
        tabs: [
          { id: "a", url: url("a"), name: "A" },
          { id: "b", url: "/app/settings" },
          "junk",
        ],
        history: ["b", "a", 7],
      })
    );
    expect(ids(parsed)).toEqual(["a"]);
    expect(parsed.history).toEqual(["a"]);
    expect(parseLibraryTabs("{not json")).toEqual(EMPTY_LIBRARY_TABS);
  });

  it("orders the history of tabs stored with use times, most recent first", () => {
    const parsed = parseLibraryTabs(
      JSON.stringify({
        libraryUrl: "/app/library/my-files",
        tabs: [
          { id: "a", url: url("a"), name: "A", usedAt: 2 },
          { id: "b", url: url("b"), name: "B", usedAt: 3 },
          { id: "c", url: url("c"), name: "C", usedAt: 1 },
        ],
      })
    );
    expect(ids(parsed)).toEqual(["a", "b", "c"]);
    expect(parsed.tabs[1]).toEqual({ id: "b", url: url("b"), name: "B" });
    expect(parsed.history).toEqual(["b", "a", "c"]);
  });
});

describe("store", () => {
  beforeEach(() => {
    window.localStorage.clear();
    resetLibraryTabsStore();
  });

  it("keeps each user's tabs in storage", () => {
    selectLibraryTabsUser("u1");
    updateLibraryTabs((state) =>
      nameFileTab(
        openFileTab(state, { id: "a", url: url("a") }, null),
        "a",
        "Plan"
      )
    );
    resetLibraryTabsStore();
    selectLibraryTabsUser("u2");
    expect(getLibraryTabs().tabs).toEqual([]);
    resetLibraryTabsStore();
    selectLibraryTabsUser("u1");
    expect(getLibraryTabs().tabs[0]?.name).toBe("Plan");
  });
});
