/**
 * @jest-environment jsdom
 */
import { useChatSessionStore } from "@/app/app/stores/useChatSessionStore";
import {
  CHAT_PANEL_STORAGE_PREFIX,
  INITIAL_RIGHT_PANEL,
  RIGHT_PANEL_BROWSER_TAB,
  RIGHT_PANEL_FILES_TAB,
  RIGHT_PANEL_SOURCES_TAB,
  rightPanelFileTab,
} from "@/lib/chat/rightPanel";
import type { PublishedFile } from "@/app/app/services/streamingModels";

const FILE_A: PublishedFile = {
  file_id: "a",
  name: "a.md",
  title: null,
  path: "/w/a.md",
  display_path: "a.md",
  size: 1,
  mime_type: "text/markdown",
  artifact_id: "artifact-a",
  version: 1,
  thumbnail_file_id: null,
  chat_id: null,
};

function panel(sessionId: string) {
  return useChatSessionStore.getState().sessions.get(sessionId)?.rightPanel;
}

function openChat(sessionId: string) {
  if (!useChatSessionStore.getState().sessions.has(sessionId))
    useChatSessionStore.getState().createSession(sessionId, {
      incognito: false,
    });
  useChatSessionStore.setState({ currentSessionId: sessionId });
}

// A reload starts with an empty store
function reload() {
  useChatSessionStore.setState({ sessions: new Map(), currentSessionId: null });
}

beforeEach(() => {
  useChatSessionStore.setState({ sessions: new Map(), currentSessionId: null });
  window.sessionStorage.clear();
});

describe("the right panel, per chat", () => {
  test("each chat keeps its own tabs, search and seen files", () => {
    const store = useChatSessionStore.getState();
    openChat("first");
    store.updateCurrentRightPanel({
      type: "openFile",
      file: FILE_A,
      pinned: false,
    });
    store.updateCurrentRightPanel({
      type: "initializeSeen",
      fileIds: ["a", "b"],
    });
    store.updateCurrentRightPanel({ type: "setSearch", search: "report" });

    openChat("second");
    expect(panel("second")?.mode).toBe("closed");
    expect(panel("second")?.seenInitialized).toBe(false);
    store.updateCurrentRightPanel({ type: "showFiles" });

    openChat("first");
    expect(panel("first")).toMatchObject({
      mode: "medium",
      search: "report",
      seenFileIds: ["a", "b"],
    });
    expect(panel("first")?.activeId).toBe(rightPanelFileTab(FILE_A));
  });

  test("switching chats, then reopening the panel restores its tabs", () => {
    const store = useChatSessionStore.getState();
    openChat("first");
    store.updateCurrentRightPanel({
      type: "openFile",
      file: FILE_A,
      pinned: false,
    });
    store.updateCurrentRightPanel({ type: "closePanel" });
    openChat("second");
    openChat("first");

    store.updateCurrentRightPanel({ type: "showFiles" });
    expect(panel("first")?.activeId).toBe(rightPanelFileTab(FILE_A));
    expect(panel("first")?.mode).toBe("medium");
  });

  test("each chat keeps its panel width through a reload of the page", () => {
    openChat("first");
    useChatSessionStore
      .getState()
      .updateCurrentRightPanel({ type: "setProportion", proportion: 0.7 });
    openChat("second");
    expect(panel("second")?.proportion).toBe(0.5);

    reload();
    openChat("first");
    expect(panel("first")?.proportion).toBe(0.7);
  });

  test("each chat keeps its open panel, tabs, active tab and history through a reload", () => {
    const store = useChatSessionStore.getState();
    const FILE_B: PublishedFile = {
      ...FILE_A,
      file_id: "b",
      name: "b.md",
      artifact_id: "artifact-b",
    };
    openChat("first");
    store.updateCurrentRightPanel({
      type: "openFile",
      file: FILE_A,
      pinned: true,
    });
    store.updateCurrentRightPanel({ type: "openBrowser" });
    store.updateCurrentRightPanel({
      type: "openFile",
      file: FILE_B,
      pinned: false,
    });
    store.updateCurrentRightPanel({
      type: "showTab",
      tabId: RIGHT_PANEL_SOURCES_TAB,
    });
    store.updateCurrentRightPanel({ type: "setMode", mode: "full" });
    const before = panel("first");

    reload();
    openChat("first");
    // The browser's pages come back from its stream, not from storage
    expect(panel("first")).toMatchObject({
      mode: "full",
      tabs: [
        RIGHT_PANEL_FILES_TAB,
        { file: FILE_A, pinned: true },
        { file: FILE_B, pinned: false },
        RIGHT_PANEL_SOURCES_TAB,
      ],
      activeId: RIGHT_PANEL_SOURCES_TAB,
      history: before?.history,
    });
    expect(before?.history).toEqual([
      rightPanelFileTab(FILE_B),
      rightPanelFileTab(FILE_A),
    ]);

    // A closed panel stays closed
    useChatSessionStore.getState().updateCurrentRightPanel({
      type: "closePanel",
    });
    reload();
    openChat("first");
    expect(panel("first")?.mode).toBe("closed");
    expect(panel("first")?.activeId).toBe(RIGHT_PANEL_SOURCES_TAB);
  });

  test("a panel stored on the browser opens on the last shown Files tab, else closes", () => {
    const store = useChatSessionStore.getState();
    openChat("first");
    store.updateCurrentRightPanel({
      type: "openFile",
      file: FILE_A,
      pinned: false,
    });
    store.updateCurrentRightPanel({ type: "openBrowser" });
    reload();
    openChat("first");
    expect(panel("first")).toMatchObject({
      mode: "medium",
      activeId: rightPanelFileTab(FILE_A),
    });

    openChat("second");
    useChatSessionStore.getState().updateCurrentRightPanel({
      type: "openBrowser",
    });
    reload();
    openChat("second");
    expect(panel("second")?.mode).toBe("closed");
    expect(panel("second")?.tabs).toEqual([]);
  });

  test("an incognito chat stores nothing, and other changes do not write storage", () => {
    const setItem = jest.spyOn(Storage.prototype, "setItem");
    try {
      useChatSessionStore
        .getState()
        .createSession("private", { incognito: true });
      openChat("private");
      const store = useChatSessionStore.getState();
      store.updateCurrentRightPanel({ type: "showFiles" });
      store.updateCurrentRightPanel({ type: "setProportion", proportion: 0.7 });
      expect(setItem).not.toHaveBeenCalled();

      openChat("first");
      store.updateCurrentRightPanel({ type: "showFiles" });
      expect(setItem).toHaveBeenCalledTimes(1);
      store.updateCurrentRightPanel({ type: "setSearch", search: "q" });
      store.updateCurrentRightPanel({ type: "markSeen", fileId: "a" });
      store.updateSessionData("first", { submittedMessage: "hello" });
      expect(setItem).toHaveBeenCalledTimes(1);
    } finally {
      setItem.mockRestore();
    }
  });

  test("malformed storage falls back to the initial panel, keeping what is valid", () => {
    const key = `${CHAT_PANEL_STORAGE_PREFIX}first`;
    for (const raw of [
      "{",
      "null",
      '"medium"',
      JSON.stringify({ mode: "huge", tabs: "files", activeId: 3 }),
      JSON.stringify({
        mode: "medium",
        tabs: [RIGHT_PANEL_BROWSER_TAB, { file: { file_id: 1 }, pinned: true }],
        activeId: RIGHT_PANEL_BROWSER_TAB,
        history: [RIGHT_PANEL_BROWSER_TAB],
      }),
    ]) {
      window.sessionStorage.setItem(key, raw);
      reload();
      openChat("first");
      expect(panel("first")).toEqual(INITIAL_RIGHT_PANEL);
    }

    // Valid tabs stay; a malformed tab, a closed tab in the history and a
    // bad width are dropped
    window.sessionStorage.setItem(
      key,
      JSON.stringify({
        proportion: 4,
        mode: "medium",
        tabs: [
          RIGHT_PANEL_SOURCES_TAB,
          { file: { ...FILE_A, size: "1" }, pinned: false },
          { file: FILE_A, pinned: false },
        ],
        activeId: "file:gone",
        history: [rightPanelFileTab(FILE_A), "file:gone", 7],
      })
    );
    reload();
    openChat("first");
    expect(panel("first")).toEqual({
      ...INITIAL_RIGHT_PANEL,
      mode: "medium",
      tabs: [RIGHT_PANEL_SOURCES_TAB, { file: FILE_A, pinned: false }],
      activeId: rightPanelFileTab(FILE_A),
      history: [rightPanelFileTab(FILE_A)],
    });
  });
});
