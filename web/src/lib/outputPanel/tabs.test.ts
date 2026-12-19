import { closePanelTab, openPanelTab } from "@/lib/outputPanel/tabs";

interface Tab {
  id: string;
  url: string;
}

const idOf = (tab: Tab) => tab.id;
const tab = (id: string, url = `/${id}`): Tab => ({ id, url });
const ids = (tabs: Tab[]) => tabs.map(idOf);

describe("openPanelTab", () => {
  const state = {
    tabs: [tab("a"), tab("b"), tab("c")],
    activeId: "a",
    history: ["a", "c", "b"],
  };

  test("by default opens a new tab at the end and keeps an open tab", () => {
    expect(ids(openPanelTab(state, tab("d"), idOf).tabs)).toEqual([
      "a",
      "b",
      "c",
      "d",
    ]);
    const reopened = openPanelTab(state, tab("b", "/new"), idOf);
    expect(reopened.tabs).toBe(state.tabs);
    expect(reopened.history).toEqual(["b", "a", "c"]);
  });

  test("insertAfterActive opens a new tab right after the active one", () => {
    const opened = openPanelTab(state, tab("d"), idOf, {
      insertAfterActive: true,
    });
    expect(ids(opened.tabs)).toEqual(["a", "d", "b", "c"]);
    expect(opened.activeId).toBe("d");
  });

  test("insertAfterActive opens a new tab last when no tab is active", () => {
    const opened = openPanelTab({ ...state, activeId: null }, tab("d"), idOf, {
      insertAfterActive: true,
    });
    expect(ids(opened.tabs)).toEqual(["a", "b", "c", "d"]);
  });

  test("replaceOpen gives an open tab the new value", () => {
    const opened = openPanelTab(state, tab("b", "/new"), idOf, {
      replaceOpen: true,
    });
    expect(opened.tabs[1]).toEqual(tab("b", "/new"));
  });

  test("maxTabs closes the least recently used other tab", () => {
    const opened = openPanelTab(state, tab("d"), idOf, { maxTabs: 3 });
    expect(ids(opened.tabs)).toEqual(["a", "c", "d"]);
    expect(opened.history).toEqual(["d", "a", "c"]);
  });

  test("maxTabs closes a tab with no history first", () => {
    const opened = openPanelTab(
      { tabs: [tab("a"), tab("b")], history: ["b"] },
      tab("c"),
      idOf,
      { maxTabs: 2 }
    );
    expect(ids(opened.tabs)).toEqual(["b", "c"]);
  });

  test("maxTabs keeps the opened tab", () => {
    const opened = openPanelTab(state, tab("d"), idOf, { maxTabs: 1 });
    expect(ids(opened.tabs)).toEqual(["d"]);
    expect(opened.history).toEqual(["d"]);
  });
});

describe("closePanelTab", () => {
  const state = {
    tabs: [tab("a"), tab("b"), tab("c")],
    activeId: "b",
    history: ["b", "a", "c"],
  };

  test("by default activates the most recently used tab", () => {
    expect(closePanelTab(state, "b", idOf).activeId).toBe("a");
  });

  test('next: "neighbour" activates the tab after the closed one', () => {
    const closed = closePanelTab(state, "b", idOf, { next: "neighbour" });
    expect(closed.activeId).toBe("c");
    expect(closed.history).toEqual(["c", "a"]);
  });

  test('next: "neighbour" activates the tab before the last tab', () => {
    const closed = closePanelTab({ ...state, activeId: "c" }, "c", idOf, {
      next: "neighbour",
    });
    expect(closed.activeId).toBe("b");
  });

  test('next: "neighbour" leaves no active tab when none is left', () => {
    const closed = closePanelTab(
      { tabs: [tab("a")], activeId: "a", history: ["a"] },
      "a",
      idOf,
      { next: "neighbour" }
    );
    expect(closed).toEqual({ tabs: [], activeId: null, history: [] });
  });

  test("closing a tab that is not active keeps the active tab", () => {
    const closed = closePanelTab(state, "a", idOf, { next: "neighbour" });
    expect(closed.activeId).toBe("b");
  });
});
