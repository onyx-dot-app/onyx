/**
 * @jest-environment jsdom
 */
import { useChatSessionStore } from "@/app/app/stores/useChatSessionStore";
import {
  contentTabId,
  openCardFileAction,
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
  useChatSessionStore.getState().takeNewChatRightPanel();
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

    useChatSessionStore.getState().updateCurrentRightPanel({
      type: "closePanel",
    });
    reload();
    openChat("first");
    expect(panel("first")?.mode).toBe("closed");
    expect(panel("first")?.activeId).toBe(RIGHT_PANEL_SOURCES_TAB);
  });

  test("a document's preview tab comes back through a reload", () => {
    const document = {
      document_id: "file__abc",
      semantic_identifier: "notes.pdf",
    };
    openChat("first");
    useChatSessionStore
      .getState()
      .updateCurrentRightPanel({ type: "openDocument", document });

    reload();
    openChat("first");
    expect(panel("first")).toMatchObject({
      mode: "medium",
      tabs: [{ document }],
      activeId: contentTabId({ document }),
    });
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

  test("a panel change made while the chat loads is stored once the load says it is not incognito", () => {
    openChat("first");
    useChatSessionStore.getState().updateCurrentRightPanel({
      type: "showFiles",
    });
    reload();
    // The reloaded chat restores its open panel before its load arrives
    useChatSessionStore.getState().setCurrentSession("first");
    expect(panel("first")?.mode).toBe("medium");
    useChatSessionStore.getState().updateCurrentRightPanel({
      type: "closePanel",
    });
    useChatSessionStore.getState().initializeSession("first");

    reload();
    useChatSessionStore.getState().setCurrentSession("first");
    expect(panel("first")?.mode).toBe("closed");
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
});

describe("the right panel of the new-chat page", () => {
  test("opens with no session, and the first send's session takes it", () => {
    useChatSessionStore.setState({ currentSessionId: null });
    useChatSessionStore
      .getState()
      .updateCurrentRightPanel(openCardFileAction(FILE_A, []));
    const opened = useChatSessionStore.getState().newChatRightPanel;
    expect(opened.mode).not.toBe("closed");
    expect(opened.activeId).toBe(rightPanelFileTab(FILE_A));

    const taken = useChatSessionStore.getState().takeNewChatRightPanel();
    expect(taken).toBe(opened);
    expect(useChatSessionStore.getState().newChatRightPanel.mode).toBe(
      "closed"
    );
    useChatSessionStore
      .getState()
      .createSession("chat-new", { incognito: false, rightPanel: taken });
    useChatSessionStore.setState({ currentSessionId: "chat-new" });
    expect(panel("chat-new")?.activeId).toBe(opened.activeId);
  });

  test.each([
    ["a chat stores the panel it takes, for a reload", false],
    ["an incognito chat never stores the panel it takes", true],
  ])("%s", (_, incognito) => {
    const store = useChatSessionStore.getState();
    store.updateCurrentRightPanel(openCardFileAction(FILE_A, []));
    store.updateCurrentRightPanel({ type: "closePanel" });
    const taken = store.takeNewChatRightPanel();
    expect(taken.tabs).not.toHaveLength(0);
    store.createSession("chat-new", { incognito, rightPanel: taken });
    expect(window.sessionStorage).toHaveLength(incognito ? 0 : 1);

    reload();
    openChat("chat-new");
    expect(panel("chat-new")?.mode).toBe("closed");
    expect(panel("chat-new")?.tabs).toEqual(incognito ? [] : taken.tabs);
  });

  test("a chat's panel change leaves the new-chat panel closed", () => {
    openChat("chat-a");
    useChatSessionStore
      .getState()
      .updateCurrentRightPanel(openCardFileAction(FILE_A, []));
    expect(useChatSessionStore.getState().newChatRightPanel.mode).toBe(
      "closed"
    );
  });
});

describe("the Sources filters", () => {
  test("start over when another answer is selected, as the message switcher does, and stay for the same answer", () => {
    openChat("first");
    const store = useChatSessionStore.getState();
    store.updateCurrentSelectedNodeForDocDisplay(2);
    store.updateCurrentRightPanel({ type: "setSourcesSearch", search: "q3" });

    store.updateCurrentSelectedNodeForDocDisplay(2);
    expect(panel("first")?.sourcesSearch).toBe("q3");

    store.updateCurrentSelectedNodeForDocDisplay(4);
    expect(panel("first")?.sourcesSearch).toBe("");
  });
});
