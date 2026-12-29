import {
  INITIAL_RIGHT_PANEL,
  contentTabId,
  RIGHT_PANEL_BROWSER_TAB,
  RIGHT_PANEL_FILES_TAB,
  openCardFileAction,
  parseStoredRightPanel,
  RIGHT_PANEL_SOURCES_TAB,
  rightPanelFileTab,
  rightPanelReducer,
  showsFiles,
  showsSources,
  type ChatRightPanelAction,
  type ChatRightPanelState,
} from "@/lib/chat/rightPanel";
import type { PublishedFile } from "@/app/app/services/streamingModels";

function apply(...actions: ChatRightPanelAction[]): ChatRightPanelState {
  return actions.reduce(rightPanelReducer, INITIAL_RIGHT_PANEL);
}

function file(artifactId: string, version = 1): PublishedFile {
  return {
    file_id: version === 1 ? artifactId : `${artifactId}-v${version}`,
    name: `${artifactId}.md`,
    title: null,
    path: `/w/${artifactId}.md`,
    display_path: `${artifactId}.md`,
    size: 1,
    mime_type: "text/markdown",
    artifact_id: `artifact-${artifactId}`,
    version,
    thumbnail_file_id: null,
    chat_id: null,
  };
}

const FILE_A = rightPanelFileTab(file("a"));
const FILE_B = rightPanelFileTab(file("b"));
const FILE_C = rightPanelFileTab(file("c"));

const openFile = (
  artifactId: string,
  version = 1,
  pinned = false
): Extract<ChatRightPanelAction, { type: "openFile" }> => ({
  type: "openFile",
  file: file(artifactId, version),
  pinned,
});
const showFiles: ChatRightPanelAction = { type: "showFiles" };
const closeTab = (tabId: string): ChatRightPanelAction => ({
  type: "closeTab",
  tabId,
});
const openBrowser: ChatRightPanelAction = { type: "openBrowser" };
const fileTabs = (state: ChatRightPanelState) =>
  state.tabs.filter((tab) => typeof tab === "object");
const tabIds = (state: ChatRightPanelState): string[] =>
  fileTabs(state).map(contentTabId);
// The open tabs in strip order, content tabs by tab ID
const stripIds = (state: ChatRightPanelState): string[] =>
  state.tabs.map((tab) => (typeof tab === "string" ? tab : contentTabId(tab)));

describe("rightPanelReducer", () => {
  test("a file opened in the background adds its tab and shows nothing new", () => {
    const shown = apply(openFile("a"));
    const added = rightPanelReducer(shown, {
      ...openFile("b"),
      background: true,
    });
    expect(added).toMatchObject({ mode: shown.mode, activeId: FILE_A });
    expect(tabIds(added)).toEqual([FILE_A, FILE_B]);
    expect(added.seenFileIds).not.toContain("b");

    const closed = rightPanelReducer(
      { ...shown, mode: "closed" },
      { ...openFile("c"), background: true }
    );
    expect(closed.mode).toBe("closed");
    expect(tabIds(closed)).toEqual([FILE_A, FILE_C]);
    expect(
      rightPanelReducer(added, { ...openFile("b"), background: true })
    ).toBe(added);
  });

  test("a draft opened in the background adds its tab and shows nothing new", () => {
    const shown = apply(openFile("a"));
    const added = rightPanelReducer(shown, {
      type: "openDraft",
      draft: { id: "d", name: "d.md" },
      background: true,
    });
    expect(added).toMatchObject({ mode: shown.mode, activeId: FILE_A });
    expect(stripIds(added)).toContain("draft:d");
  });

  test("a document that the model writes shows in a draft tab, which its saved file takes", () => {
    const opened = apply(openFile("a"), {
      type: "openDraft",
      draft: { id: "d1", name: "duck.md" },
    });
    expect(tabIds(opened)).toEqual([FILE_A, "draft:d1"]);
    expect(opened.activeId).toBe("draft:d1");
    const settled = rightPanelReducer(opened, {
      type: "settleDraft",
      draftId: "d1",
      file: file("b"),
    });
    expect(tabIds(settled)).toEqual([FILE_A, FILE_B]);
    expect(settled.activeId).toBe(FILE_B);
    expect(settled.history).not.toContain("draft:d1");
    expect(settled.seenFileIds).toContain(file("b").file_id);
  });

  test("a new version of an open file drops its draft tab for the file's tab", () => {
    const settled = apply(
      openFile("a"),
      { type: "openDraft", draft: { id: "d1", name: "a.md" } },
      { type: "settleDraft", draftId: "d1", file: file("a", 2) }
    );
    expect(tabIds(settled)).toEqual([FILE_A]);
    expect(settled.activeId).toBe(FILE_A);
  });

  test("a saved draft on view replaces the pinned older version in its file's tab", () => {
    const settled = apply(
      openFile("a", 1, true),
      { type: "openDraft", draft: { id: "d1", name: "a.md" } },
      { type: "settleDraft", draftId: "d1", file: file("a", 2) }
    );
    expect(fileTabs(settled)).toEqual([{ file: file("a", 2), pinned: false }]);
    expect(settled.seenFileIds).toContain(file("a", 2).file_id);
  });

  test("a draft saved in the background stays new and leaves a pinned tab as it is", () => {
    const settled = apply(
      openFile("a", 1, true),
      openFile("b"),
      {
        type: "openDraft",
        draft: { id: "d1", name: "a.md" },
        background: true,
      },
      { type: "settleDraft", draftId: "d1", file: file("a", 2) }
    );
    expect(settled.activeId).toBe(FILE_B);
    expect(fileTabs(settled)[0]).toEqual({ file: file("a"), pinned: true });
    expect(settled.seenFileIds).not.toContain(file("a", 2).file_id);
  });

  test("a draft whose write saved no file closes its tab", () => {
    const state = apply(
      openFile("a"),
      { type: "openDraft", draft: { id: "d1", name: "duck.md" } },
      { type: "settleDraft", draftId: "d1", file: null }
    );
    expect(tabIds(state)).toEqual([FILE_A]);
    expect(state.activeId).toBe(FILE_A);
  });

  test("a closed draft tab stays closed when its file is saved", () => {
    const state = apply(
      openFile("a"),
      { type: "openDraft", draft: { id: "d1", name: "duck.md" } },
      closeTab("draft:d1"),
      { type: "settleDraft", draftId: "d1", file: file("b") }
    );
    expect(tabIds(state)).toEqual([FILE_A]);
  });

  test("a stored panel drops its draft tabs", () => {
    const state = apply(openFile("a"), {
      type: "openDraft",
      draft: { id: "d1", name: "duck.md" },
    });
    const restored = parseStoredRightPanel(JSON.parse(JSON.stringify(state)));
    expect(
      restored.tabs?.map((tab) =>
        typeof tab === "string" ? tab : contentTabId(tab)
      )
    ).not.toContain("draft:d1");
  });

  test("the panel shows one tab at a time; closing the panel hides it, keeping its tabs", () => {
    let state = apply({ type: "showTab", tabId: RIGHT_PANEL_SOURCES_TAB });
    expect(showsSources(state)).toBe(true);
    state = rightPanelReducer(state, {
      type: "showTab",
      tabId: RIGHT_PANEL_FILES_TAB,
    });
    expect(showsFiles(state)).toBe(true);
    expect(showsSources(state)).toBe(false);

    state = rightPanelReducer(state, { type: "closePanel" });
    expect(state.mode).toBe("closed");
    expect(state.activeId).toBe(RIGHT_PANEL_FILES_TAB);
  });

  test("closing the active file returns to the tab used before it", () => {
    let state = apply(openFile("a"), openFile("b"), openFile("c"));
    state = rightPanelReducer(state, { type: "showTab", tabId: FILE_A });
    state = rightPanelReducer(state, { type: "showTab", tabId: FILE_C });
    state = rightPanelReducer(state, closeTab(FILE_C));
    expect(state.activeId).toBe(FILE_A);
    expect(tabIds(state)).toEqual([FILE_A, FILE_B]);
  });

  test("every tab opens at the end, in the order it opened; an open tab shows in place", () => {
    let state = apply(openBrowser, openFile("a"), {
      type: "showTab",
      tabId: RIGHT_PANEL_FILES_TAB,
    });
    expect(stripIds(state)).toEqual([
      RIGHT_PANEL_BROWSER_TAB,
      FILE_A,
      RIGHT_PANEL_FILES_TAB,
    ]);
    state = rightPanelReducer(state, {
      type: "showTab",
      tabId: RIGHT_PANEL_SOURCES_TAB,
    });
    state = rightPanelReducer(state, openFile("b"));
    const order = [
      RIGHT_PANEL_BROWSER_TAB,
      FILE_A,
      RIGHT_PANEL_FILES_TAB,
      RIGHT_PANEL_SOURCES_TAB,
      FILE_B,
    ];
    expect(stripIds(state)).toEqual(order);
    state = rightPanelReducer(state, showFiles);
    state = rightPanelReducer(state, openBrowser);
    state = rightPanelReducer(state, openFile("a"));
    expect(stripIds(state)).toEqual(order);
    expect(state.activeId).toBe(FILE_A);
    state = rightPanelReducer(state, closeTab(RIGHT_PANEL_FILES_TAB));
    state = rightPanelReducer(state, showFiles);
    state = rightPanelReducer(state, {
      type: "showTab",
      tabId: RIGHT_PANEL_FILES_TAB,
    });
    expect(stripIds(state)).toEqual([
      RIGHT_PANEL_BROWSER_TAB,
      FILE_A,
      RIGHT_PANEL_SOURCES_TAB,
      FILE_B,
      RIGHT_PANEL_FILES_TAB,
    ]);
  });

  test("a file tab moves among the file tabs, past the fixed tabs", () => {
    const state = apply(
      openFile("a"),
      { type: "showTab", tabId: RIGHT_PANEL_SOURCES_TAB },
      openFile("b")
    );
    const moved = rightPanelReducer(state, {
      type: "reorderTab",
      tabId: FILE_B,
      overTabId: FILE_A,
    });
    expect(stripIds(moved)).toEqual([
      RIGHT_PANEL_FILES_TAB,
      FILE_B,
      FILE_A,
      RIGHT_PANEL_SOURCES_TAB,
    ]);
    expect(
      rightPanelReducer(state, {
        type: "reorderTab",
        tabId: FILE_A,
        overTabId: RIGHT_PANEL_SOURCES_TAB,
      })
    ).toBe(state);
  });

  test("an artifact has one tab, which takes the version that opens it", () => {
    let state = apply(openFile("a", 1), openFile("b"));
    // An older card pins the tab to its version, in the tab's place
    state = rightPanelReducer(state, openFile("a", 2, true));
    expect(tabIds(state)).toEqual([FILE_A, FILE_B]);
    expect(state.activeId).toBe(FILE_A);
    expect(fileTabs(state)[0]).toEqual({ file: file("a", 2), pinned: true });
    state = rightPanelReducer(state, openFile("a", 3));
    expect(fileTabs(state)[0]).toEqual({ file: file("a", 3), pinned: false });
    expect(state.seenFileIds).toEqual(["a", "b", "a-v2", "a-v3"]);
  });

  test("a file saved without an artifact has its own tab", () => {
    const unversioned = { ...file("a"), artifact_id: null, version: null };
    const state = apply(openFile("a"), {
      type: "openFile",
      file: unversioned,
      pinned: false,
    });
    expect(tabIds(state)).toEqual([FILE_A, rightPanelFileTab(unversioned)]);
  });

  test("a reply card pins its tab only to an older version", () => {
    const files = [file("a", 2), file("b")];
    expect(openCardFileAction(file("a", 1), files)).toEqual(
      openFile("a", 1, true)
    );
    expect(openCardFileAction(file("a", 2), files)).toEqual(
      openFile("a", 2, false)
    );
  });

  test("a link that names a version pins its tab to that version", () => {
    const files = [file("a", 2), file("b")];
    expect(openCardFileAction(file("a", 2), files, true)).toEqual(
      openFile("a", 2, true)
    );
  });

  test("a card saved without an artifact opens the tab of its listed file", () => {
    const files = [file("a"), file("b")];
    const card = { ...file("a"), artifact_id: null, version: null };
    expect(openCardFileAction(card, files)).toEqual(openFile("a"));
    const unlisted = { ...file("c"), artifact_id: null, version: null };
    expect(openCardFileAction(unlisted, files)).toEqual({
      type: "openFile",
      file: unlisted,
      pinned: false,
    });
  });

  test("a shown file is seen", () => {
    const state = apply({ type: "markSeen", fileId: "a-v2" });
    expect(state.seenFileIds).toEqual(["a-v2"]);
    expect(rightPanelReducer(state, { type: "markSeen", fileId: "a-v2" })).toBe(
      state
    );
  });

  test("the Files list and Sources cannot move", () => {
    const state = apply(openFile("a"));
    expect(
      rightPanelReducer(state, {
        type: "reorderTab",
        tabId: RIGHT_PANEL_SOURCES_TAB,
        overTabId: FILE_A,
      })
    ).toBe(state);
  });

  test("a document opens its preview in one tab, after the open tabs", () => {
    const document = {
      document_id: "file__abc",
      semantic_identifier: "notes.pdf",
    };
    let state = apply(openFile("a"), { type: "openDocument", document });
    expect(tabIds(state)).toEqual([FILE_A, contentTabId({ document })]);
    expect(state.activeId).toBe(contentTabId({ document }));
    expect(showsFiles(state)).toBe(true);
    state = rightPanelReducer(state, { type: "showTab", tabId: FILE_A });
    state = rightPanelReducer(state, { type: "openDocument", document });
    expect(tabIds(state)).toEqual([FILE_A, contentTabId({ document })]);
    expect(state.activeId).toBe(contentTabId({ document }));
    // Closing it returns to the tab used before it
    state = rightPanelReducer(state, closeTab(contentTabId({ document })));
    expect(state.activeId).toBe(FILE_A);
  });

  test("another answer's sources start without the search and filters", () => {
    const filtered = apply(
      { type: "setSourcesSearch", search: "pricing" },
      { type: "setSourcesConnectors", connectors: ["slack"] },
      { type: "setSourcesUpdated", updated: "week" }
    );
    const reset = rightPanelReducer(filtered, { type: "resetSourcesFilters" });
    expect(reset).toMatchObject({
      sourcesSearch: "",
      sourcesConnectors: [],
      sourcesUpdated: null,
    });
    expect(rightPanelReducer(reset, { type: "resetSourcesFilters" })).toBe(
      reset
    );
  });

  test("a file tab moves to the place of the tab it drops on", () => {
    const state = apply(openFile("a"), openFile("b"), openFile("c"));

    // Forward: A takes B's place, after B
    const forward = rightPanelReducer(state, {
      type: "reorderTab",
      tabId: FILE_A,
      overTabId: FILE_B,
    });
    expect(tabIds(forward)).toEqual([FILE_B, FILE_A, FILE_C]);
    // Back: C takes B's place, before B
    const back = rightPanelReducer(forward, {
      type: "reorderTab",
      tabId: FILE_C,
      overTabId: FILE_B,
    });
    expect(tabIds(back)).toEqual([FILE_C, FILE_B, FILE_A]);
  });

  test("the files listed when the panel first shows files are seen; later ones once opened", () => {
    // A card opens a file before the panel lists the others
    let state = apply(openFile("b"));
    expect(state.seenFileIds).toEqual(["b"]);
    state = rightPanelReducer(state, {
      type: "initializeSeen",
      fileIds: ["a", "b", "c"],
    });
    expect(state.seenFileIds).toEqual(["b", "a", "c"]);
    // Only the first showing marks the listed files
    expect(
      rightPanelReducer(state, {
        type: "initializeSeen",
        fileIds: ["a", "b", "c", "d"],
      })
    ).toBe(state);
    expect(rightPanelReducer(state, openFile("d")).seenFileIds).toContain("d");
  });

  test("a file that opens the panel opens the Files list too; closing it shows the Files list", () => {
    let state = apply(openFile("a"));
    expect(state.tabs.includes(RIGHT_PANEL_FILES_TAB)).toBe(true);
    state = rightPanelReducer(state, closeTab(FILE_A));
    expect(state.activeId).toBe(RIGHT_PANEL_FILES_TAB);
    expect(fileTabs(state)).toEqual([]);
  });

  test("a file opened on Sources leaves the Files list closed", () => {
    let state = apply(
      { type: "showTab", tabId: RIGHT_PANEL_SOURCES_TAB },
      openFile("a")
    );
    expect(state.tabs.includes(RIGHT_PANEL_FILES_TAB)).toBe(false);
    state = rightPanelReducer(state, closeTab(FILE_A));
    expect(state.activeId).toBe(RIGHT_PANEL_SOURCES_TAB);
  });

  describe("the Files list and Sources tabs", () => {
    const showSources: ChatRightPanelAction = {
      type: "showTab",
      tabId: RIGHT_PANEL_SOURCES_TAB,
    };

    test("stay open while other tabs show", () => {
      const state = apply(showFiles, showSources, openBrowser, openFile("a"));
      expect(state.tabs.includes(RIGHT_PANEL_FILES_TAB)).toBe(true);
      expect(state.tabs.includes(RIGHT_PANEL_SOURCES_TAB)).toBe(true);
      expect(state.tabs.includes(RIGHT_PANEL_BROWSER_TAB)).toBe(true);
      expect(state.activeId).toBe(FILE_A);
    });

    test("a resumed browser shows only when asked, in an open panel", () => {
      const files = apply(showFiles);
      const shown = rightPanelReducer(files, {
        type: "resumeBrowser",
        show: true,
      });
      expect(shown.tabs.includes(RIGHT_PANEL_BROWSER_TAB)).toBe(true);
      expect(shown.activeId).toBe(RIGHT_PANEL_BROWSER_TAB);
      const kept = rightPanelReducer(files, {
        type: "resumeBrowser",
        show: false,
      });
      expect(kept.tabs.includes(RIGHT_PANEL_BROWSER_TAB)).toBe(true);
      expect(kept.activeId).toBe(RIGHT_PANEL_FILES_TAB);
      const closed = rightPanelReducer(
        rightPanelReducer(files, { type: "closePanel" }),
        { type: "resumeBrowser", show: true }
      );
      expect(closed.tabs.includes(RIGHT_PANEL_BROWSER_TAB)).toBe(true);
      expect(closed.mode).toBe("closed");
      // An open browser stays as it is
      expect(
        rightPanelReducer(shown, { type: "resumeBrowser", show: false })
      ).toBe(shown);
    });

    test("open once: opening again shows the open tab", () => {
      const state = apply(showFiles, showSources);
      const files = rightPanelReducer(state, showFiles);
      expect(files.activeId).toBe(RIGHT_PANEL_FILES_TAB);
      expect(files.history).toEqual([RIGHT_PANEL_FILES_TAB]);
      expect(rightPanelReducer(files, showFiles)).toEqual(files);
      const sources = rightPanelReducer(files, showSources);
      expect(rightPanelReducer(sources, showSources)).toEqual(sources);
    });

    test("close as other tabs and open again", () => {
      let state = apply(showFiles, showSources, openFile("a"), showFiles);
      state = rightPanelReducer(state, closeTab(RIGHT_PANEL_FILES_TAB));
      expect(state.tabs.includes(RIGHT_PANEL_FILES_TAB)).toBe(false);
      expect(state.activeId).toBe(FILE_A);
      expect(state.history).toEqual([FILE_A]);

      state = rightPanelReducer(state, closeTab(RIGHT_PANEL_SOURCES_TAB));
      expect(state.tabs.includes(RIGHT_PANEL_SOURCES_TAB)).toBe(false);
      expect(state.activeId).toBe(FILE_A);
      expect(rightPanelReducer(state, closeTab(RIGHT_PANEL_SOURCES_TAB))).toBe(
        state
      );

      state = rightPanelReducer(state, showSources);
      expect(state.tabs.includes(RIGHT_PANEL_SOURCES_TAB)).toBe(true);
      expect(state.activeId).toBe(RIGHT_PANEL_SOURCES_TAB);
    });

    test("closing the active one shows the last shown Files tab, else Sources, else the browser", () => {
      let state = apply(openBrowser, showSources, showFiles);
      state = rightPanelReducer(state, closeTab(RIGHT_PANEL_FILES_TAB));
      expect(state.activeId).toBe(RIGHT_PANEL_SOURCES_TAB);
      state = rightPanelReducer(state, closeTab(RIGHT_PANEL_SOURCES_TAB));
      expect(state.activeId).toBe(RIGHT_PANEL_BROWSER_TAB);
      expect(state.mode).toBe("medium");
    });

    test("closing the last tab closes the panel", () => {
      let state = apply(showSources);
      state = rightPanelReducer(state, closeTab(RIGHT_PANEL_SOURCES_TAB));
      expect(state.mode).toBe("closed");

      state = apply(showFiles, closeTab(RIGHT_PANEL_FILES_TAB));
      expect(state.mode).toBe("closed");
      state = rightPanelReducer(state, showFiles);
      expect(state.tabs.includes(RIGHT_PANEL_FILES_TAB)).toBe(true);
      expect(state.activeId).toBe(RIGHT_PANEL_FILES_TAB);
    });
  });

  test("showing Files after Sources restores the last Files tab", () => {
    let state = apply(openFile("a"), {
      type: "showTab",
      tabId: RIGHT_PANEL_FILES_TAB,
    });
    state = rightPanelReducer(state, {
      type: "showTab",
      tabId: RIGHT_PANEL_SOURCES_TAB,
    });
    state = rightPanelReducer(state, showFiles);
    expect(showsFiles(state)).toBe(true);
    expect(state.activeId).toBe(RIGHT_PANEL_FILES_TAB);
  });

  test("showing Files opens a chat without files on the Files list", () => {
    const state = apply(showFiles);
    expect(state.mode).toBe("medium");
    expect(state.activeId).toBe(RIGHT_PANEL_FILES_TAB);
  });

  test("hiding Sources closes its tab, and the panel only when Sources is active", () => {
    const files = apply(showFiles);
    expect(rightPanelReducer(files, { type: "hideSources" })).toBe(files);

    const behindFiles = apply(
      { type: "showTab", tabId: RIGHT_PANEL_SOURCES_TAB },
      showFiles
    );
    const hidden = rightPanelReducer(behindFiles, { type: "hideSources" });
    expect(hidden.tabs.includes(RIGHT_PANEL_SOURCES_TAB)).toBe(false);
    expect(hidden.mode).not.toBe("closed");
    expect(hidden.activeId).toBe(RIGHT_PANEL_FILES_TAB);

    const sources = apply({ type: "showTab", tabId: RIGHT_PANEL_SOURCES_TAB });
    const closed = rightPanelReducer(sources, { type: "hideSources" });
    expect(closed.mode).toBe("closed");
    expect(closed.tabs.includes(RIGHT_PANEL_SOURCES_TAB)).toBe(false);
  });

  test("closing the active tab shows an open Files list that was never shown", () => {
    const state = apply(
      openFile("a"),
      { type: "showTab", tabId: RIGHT_PANEL_SOURCES_TAB },
      closeTab(FILE_A),
      closeTab(RIGHT_PANEL_SOURCES_TAB)
    );
    expect(state.mode).not.toBe("closed");
    expect(state.activeId).toBe(RIGHT_PANEL_FILES_TAB);
  });

  test("full size ends when the panel closes", () => {
    let state = apply(showFiles, { type: "setMode", mode: "full" });
    expect(state.mode).toBe("full");
    state = rightPanelReducer(state, { type: "closePanel" });
    state = rightPanelReducer(state, showFiles);
    expect(state.mode).toBe("medium");
  });

  describe("the Browser tab", () => {
    test("opens the panel on the Browser, which is not a Files tab", () => {
      const state = apply(openBrowser);
      expect(state.tabs.includes(RIGHT_PANEL_BROWSER_TAB)).toBe(true);
      expect(state.activeId).toBe(RIGHT_PANEL_BROWSER_TAB);
      expect(showsFiles(state)).toBe(false);
      expect(showsSources(state)).toBe(false);
      expect(state.mode).toBe("medium");
    });

    test("opening it again while shown keeps the state", () => {
      const state = apply(openBrowser);
      expect(rightPanelReducer(state, openBrowser)).toBe(state);
    });

    test("showTab reaches it only while it is open", () => {
      const closed = apply(showFiles);
      expect(
        rightPanelReducer(closed, {
          type: "showTab",
          tabId: RIGHT_PANEL_BROWSER_TAB,
        })
      ).toBe(closed);

      const state = apply(openBrowser, openFile("a"), {
        type: "showTab",
        tabId: RIGHT_PANEL_BROWSER_TAB,
      });
      expect(state.activeId).toBe(RIGHT_PANEL_BROWSER_TAB);
      expect(tabIds(state)).toEqual([FILE_A]);
    });

    test("stays open while another tab shows, and the panel toggle comes back to Files", () => {
      let state = apply(openBrowser, openFile("a"));
      expect(state.tabs.includes(RIGHT_PANEL_BROWSER_TAB)).toBe(true);
      expect(state.activeId).not.toBe(RIGHT_PANEL_BROWSER_TAB);
      state = apply(openBrowser, { type: "closePanel" }, showFiles);
      expect(state.tabs.includes(RIGHT_PANEL_BROWSER_TAB)).toBe(true);
      expect(state.activeId).toBe(RIGHT_PANEL_FILES_TAB);
    });

    test("closing it hands the active state to the last shown Files tab", () => {
      let state = apply(openFile("a"), openBrowser);
      state = rightPanelReducer(state, closeTab(RIGHT_PANEL_BROWSER_TAB));
      expect(state.tabs.includes(RIGHT_PANEL_BROWSER_TAB)).toBe(false);
      expect(state.activeId).toBe(FILE_A);
      expect(state.mode).toBe("medium");

      state = apply(showFiles, openBrowser, closeTab(RIGHT_PANEL_BROWSER_TAB));
      expect(state.activeId).toBe(RIGHT_PANEL_FILES_TAB);

      state = apply(openBrowser, closeTab(RIGHT_PANEL_BROWSER_TAB));
      expect(state.mode).toBe("closed");
    });

    test("closing it while hidden keeps the active tab", () => {
      const state = apply(openBrowser, openFile("b"));
      const closed = rightPanelReducer(
        state,
        closeTab(RIGHT_PANEL_BROWSER_TAB)
      );
      expect(closed.tabs.includes(RIGHT_PANEL_BROWSER_TAB)).toBe(false);
      expect(closed.activeId).toBe(FILE_B);
      expect(rightPanelReducer(closed, closeTab(RIGHT_PANEL_BROWSER_TAB))).toBe(
        closed
      );
    });
  });
});

describe("parseStoredRightPanel", () => {
  const panelOf = (stored: unknown): ChatRightPanelState => ({
    ...INITIAL_RIGHT_PANEL,
    ...parseStoredRightPanel(stored),
  });

  test("malformed values fall back to the initial panel", () => {
    for (const stored of [
      null,
      "medium",
      { mode: "huge", tabs: "files", activeId: 3 },
      {
        mode: "medium",
        tabs: [RIGHT_PANEL_BROWSER_TAB, { file: { file_id: 1 }, pinned: true }],
        activeId: RIGHT_PANEL_BROWSER_TAB,
        history: [RIGHT_PANEL_BROWSER_TAB],
      },
    ])
      expect(panelOf(stored)).toEqual(INITIAL_RIGHT_PANEL);
  });

  test("valid tabs stay; a malformed tab, a closed tab in the history and a bad width are dropped", () => {
    expect(
      panelOf({
        proportion: 4,
        mode: "medium",
        tabs: [
          RIGHT_PANEL_SOURCES_TAB,
          { file: { ...file("a"), size: "1" }, pinned: false },
          { file: file("a"), pinned: false },
        ],
        activeId: "file:gone",
        history: [FILE_A, "file:gone", 7],
      })
    ).toEqual({
      ...INITIAL_RIGHT_PANEL,
      mode: "medium",
      tabs: [RIGHT_PANEL_SOURCES_TAB, { file: file("a"), pinned: false }],
      activeId: FILE_A,
      history: [FILE_A],
    });
  });

  test("a stored file tab with a stray document field stays a file tab", () => {
    expect(
      panelOf({
        mode: "medium",
        tabs: [{ file: file("a"), pinned: false, document: null }],
        activeId: FILE_A,
        history: [FILE_A],
      }).tabs
    ).toEqual([{ file: file("a"), pinned: false }]);
  });

  test("an active tab that is not restored gives way to the last shown Files tab, else the first tab", () => {
    const tabs = [
      RIGHT_PANEL_SOURCES_TAB,
      { file: file("a"), pinned: false },
      { file: file("b"), pinned: true },
    ];
    expect(
      parseStoredRightPanel({
        mode: "full",
        tabs,
        activeId: RIGHT_PANEL_BROWSER_TAB,
        history: [FILE_B, FILE_A],
      })
    ).toMatchObject({ mode: "full", activeId: FILE_B });
    expect(
      parseStoredRightPanel({
        mode: "full",
        tabs,
        activeId: RIGHT_PANEL_BROWSER_TAB,
      })
    ).toMatchObject({ mode: "full", activeId: RIGHT_PANEL_SOURCES_TAB });
  });
});
