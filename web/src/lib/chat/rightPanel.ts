/**
 * The state and transitions of the chat's right panel: its mode, its tabs,
 * width, Files search and seen files. The open tabs are one ordered list:
 * the Files list, Sources, the browser, and the file and document tabs, each
 * at the place
 * where it opened, by the output panel's shared tab rules. The Files list,
 * Sources and the browser open at most once each and cannot move. The
 * browser's pages and its selected page come from its stream, not from this
 * state. The chat store applies the transitions per chat session; the shared
 * view applies them with useReducer.
 */
import * as yup from "yup";
import {
  closePanelTab,
  movePanelTab,
  openPanelTab,
} from "@/lib/outputPanel/tabs";
import {
  DEFAULT_PANEL_PROPORTION,
  type OutputPanelMode,
} from "@/lib/outputPanel/layout";
import type { PublishedFile } from "@/app/app/services/streamingModels";
import type { MinimalOnyxDocument } from "@/lib/search/types";
import type { TimeFilter } from "@opal/time";
import { artifactKey, newestVersion } from "@/lib/chat/publishedFiles";

export const RIGHT_PANEL_FILES_TAB = "files";
export const RIGHT_PANEL_SOURCES_TAB = "sources";
export const RIGHT_PANEL_BROWSER_TAB = "browser";
const FILE_TAB_PREFIX = "file:";
const DOCUMENT_TAB_PREFIX = "document:";
const DRAFT_TAB_PREFIX = "draft:";
export const CHAT_PANEL_STORAGE_PREFIX = "onyx:chat:output-panel:v1:";

/** The tab ID of a published file's artifact. */
export function rightPanelFileTab(
  file: Pick<PublishedFile, "artifact_id" | "file_id">
): string {
  return `${FILE_TAB_PREFIX}${artifactKey(file)}`;
}

/**
 * The Files list or a content tab (a file or a document), as opposed to
 * Sources or the browser.
 */
function isFilesTab(tabId: string): boolean {
  return tabId !== RIGHT_PANEL_SOURCES_TAB && tabId !== RIGHT_PANEL_BROWSER_TAB;
}

/**
 * An open file tab: one per artifact. It shows the newest version of its
 * artifact that the chat knows, or, when pinned, the version it opened with.
 */
export interface ChatFileTab {
  file: PublishedFile;
  pinned: boolean;
}

/** An open preview of a document that the chat cites or holds. */
export interface ChatDocumentTab {
  document: MinimalOnyxDocument;
}

/**
 * A document that the model writes, while its text streams
 * (lib/chat/documentDrafts.ts). When the Library file is saved, a file tab
 * takes its place. It is not stored.
 */
export interface ChatDraftTab {
  draft: { id: string; name: string };
}

/**
 * A tab with content of its own: a published file, a document, or a draft.
 */
export type ChatContentTab = ChatFileTab | ChatDocumentTab | ChatDraftTab;

export function isDocumentTab(tab: ChatContentTab): tab is ChatDocumentTab {
  return "document" in tab;
}

export function isDraftTab(tab: ChatContentTab): tab is ChatDraftTab {
  return "draft" in tab;
}

export function isFileTab(tab: ChatPanelTab): tab is ChatFileTab {
  return typeof tab !== "string" && !isDocumentTab(tab) && !isDraftTab(tab);
}

/** A content tab's ID. */
export function contentTabId(tab: ChatContentTab): string {
  if (isDraftTab(tab)) return `${DRAFT_TAB_PREFIX}${tab.draft.id}`;
  return isDocumentTab(tab)
    ? `${DOCUMENT_TAB_PREFIX}${tab.document.document_id}`
    : rightPanelFileTab(tab.file);
}

/** An open tab: the Files list, Sources, the browser, a file or a document. */
export type ChatPanelTab =
  | typeof RIGHT_PANEL_FILES_TAB
  | typeof RIGHT_PANEL_SOURCES_TAB
  | typeof RIGHT_PANEL_BROWSER_TAB
  | ChatContentTab;
const idOf = (tab: ChatPanelTab): string =>
  typeof tab === "string" ? tab : contentTabId(tab);

export interface ChatRightPanelState {
  mode: OutputPanelMode;
  // The open tabs, in strip order. A file tab keeps the file that it opened
  // with, also when the Files list does not hold it; a document tab keeps
  // its document. While the browser is
  // open, its pages show as tabs in its place and its view stays mounted;
  // the browser selects the page that it shows.
  tabs: ChatPanelTab[];
  // The active tab: the Files list, Sources, the browser or a content tab
  activeId: string;
  // The Files list and the open content tabs by most recent use. It picks the
  // tab after a closed one, and the tab that the panel toggle shows again.
  history: string[];
  proportion: number;
  search: string;
  // The Sources search and filters: the connectors shown (all when empty)
  // and how recently the documents changed
  sourcesSearch: string;
  sourcesConnectors: string[];
  sourcesUpdated: TimeFilter | null;
  seenFileIds: string[];
  // Whether the panel has shown files yet. The files listed then count as
  // seen; files published later are new until opened.
  seenInitialized: boolean;
}

export const INITIAL_RIGHT_PANEL: ChatRightPanelState = {
  mode: "closed",
  tabs: [],
  activeId: RIGHT_PANEL_SOURCES_TAB,
  history: [],
  proportion: DEFAULT_PANEL_PROPORTION,
  search: "",
  sourcesSearch: "",
  sourcesConnectors: [],
  sourcesUpdated: null,
  seenFileIds: [],
  seenInitialized: false,
};

export type ChatRightPanelAction =
  // Shows the panel on the Files list, Sources, the open browser or an open
  // content tab
  | { type: "showTab"; tabId: string }
  // Opens the browser and shows it
  | { type: "openBrowser" }
  // Opens the browser, which already has pages, and shows it on `show`
  | { type: "resumeBrowser"; show: boolean }
  | { type: "showFiles" }
  // Opens a file's tab and shows it; in the background, only adds the tab
  | ({ type: "openFile"; background?: boolean } & ChatFileTab)
  | ({ type: "openDocument" } & ChatDocumentTab)
  // Opens the tab of a document that the model writes, and shows it; in the
  // background, only adds the tab
  | ({ type: "openDraft"; background?: boolean } & ChatDraftTab)
  // The draft's write ended: the tab of its saved Library file takes the
  // draft's place, or, with no file saved, the draft's tab closes
  | { type: "settleDraft"; draftId: string; file: PublishedFile | null }
  // Closes a tab. A closed active tab gives way to the last shown Files tab,
  // else its neighbor; without one, the panel closes.
  | { type: "closeTab"; tabId: string }
  // Moves a content tab to another content tab's place, as a drop on that
  // tab does
  | { type: "reorderTab"; tabId: string; overTabId: string }
  | { type: "closePanel" }
  | { type: "hideSources" }
  | { type: "setMode"; mode: Exclude<OutputPanelMode, "closed"> }
  | { type: "setProportion"; proportion: number }
  | { type: "setSearch"; search: string }
  | { type: "setSourcesSearch"; search: string }
  | { type: "setSourcesConnectors"; connectors: string[] }
  | { type: "setSourcesUpdated"; updated: TimeFilter | null }
  | { type: "resetSourcesFilters" }
  // The panel shows files for the first time: the listed ones count as seen
  | { type: "initializeSeen"; fileIds: string[] }
  | { type: "markSeen"; fileId: string };

/** Opens `target` at the end, unless it is open, and shows it. */
function activate(
  state: ChatRightPanelState,
  target: ChatPanelTab
): ChatRightPanelState {
  const mode = state.mode === "closed" ? "medium" : state.mode;
  const id = idOf(target);
  if (
    typeof target === "string" &&
    state.mode === mode &&
    state.activeId === id &&
    state.tabs.includes(target)
  )
    return state;
  const opened = openPanelTab(
    { tabs: state.tabs, history: state.history },
    target,
    idOf
  );
  return {
    ...state,
    mode,
    tabs:
      typeof target === "string"
        ? opened.tabs
        : opened.tabs.map((tab) => (idOf(tab) === id ? target : tab)),
    activeId: id,
    // The history holds only the Files list and content tabs
    history: isFilesTab(id) ? opened.history : state.history,
  };
}

/** Adds `target` at the end, unless it is open, and shows nothing new. */
function addTab(
  state: ChatRightPanelState,
  target: ChatContentTab
): ChatRightPanelState {
  const id = idOf(target);
  return state.tabs.some((tab) => idOf(tab) === id)
    ? state
    : { ...state, tabs: [...state.tabs, target] };
}

function markSeen(
  state: ChatRightPanelState,
  fileIds: string[]
): ChatRightPanelState {
  return fileIds.every((id) => state.seenFileIds.includes(id))
    ? state
    : {
        ...state,
        seenFileIds: [...new Set([...state.seenFileIds, ...fileIds])],
      };
}

export function rightPanelReducer(
  state: ChatRightPanelState,
  action: ChatRightPanelAction
): ChatRightPanelState {
  const open = state.mode !== "closed";
  const openTab = (tabId: string | undefined) =>
    state.tabs.find((tab) => idOf(tab) === tabId);
  switch (action.type) {
    case "showTab": {
      const target =
        openTab(action.tabId) ??
        (action.tabId === RIGHT_PANEL_FILES_TAB ||
        action.tabId === RIGHT_PANEL_SOURCES_TAB
          ? action.tabId
          : undefined);
      return target === undefined ? state : activate(state, target);
    }
    case "openBrowser":
      return activate(state, RIGHT_PANEL_BROWSER_TAB);
    case "resumeBrowser": {
      if (state.tabs.includes(RIGHT_PANEL_BROWSER_TAB)) return state;
      const resumed: ChatRightPanelState = {
        ...state,
        tabs: [...state.tabs, RIGHT_PANEL_BROWSER_TAB],
      };
      return action.show && open
        ? activate(resumed, RIGHT_PANEL_BROWSER_TAB)
        : resumed;
    }
    case "showFiles":
      return activate(
        state,
        openTab(state.history[0]) ?? RIGHT_PANEL_FILES_TAB
      );
    case "openFile": {
      if (action.background)
        return addTab(state, { file: action.file, pinned: action.pinned });
      const seen = markSeen(state, [action.file.file_id]);
      return activate(
        open || seen.tabs.includes(RIGHT_PANEL_FILES_TAB)
          ? seen
          : { ...seen, tabs: [...seen.tabs, RIGHT_PANEL_FILES_TAB] },
        { file: action.file, pinned: action.pinned }
      );
    }
    case "openDocument":
      // The tab keeps only what names and loads the document
      return activate(state, {
        document: {
          document_id: action.document.document_id,
          semantic_identifier: action.document.semantic_identifier,
          file_id: action.document.file_id,
        },
      });
    case "openDraft":
      return action.background
        ? addTab(state, { draft: action.draft })
        : activate(state, { draft: action.draft });
    case "settleDraft": {
      const draftId = `${DRAFT_TAB_PREFIX}${action.draftId}`;
      if (openTab(draftId) === undefined) return state;
      if (action.file === null)
        return rightPanelReducer(state, { type: "closeTab", tabId: draftId });
      const settled: ChatFileTab = { file: action.file, pinned: false };
      const fileId = idOf(settled);
      const active = state.activeId === draftId;
      // A file tab open already keeps its place, and the draft's tab goes. It
      // then shows the saved version when the draft was the tab on view, also
      // if it was pinned to an older one.
      const tabs = openTab(fileId)
        ? state.tabs
            .filter((tab) => idOf(tab) !== draftId)
            .map((tab) => (active && idOf(tab) === fileId ? settled : tab))
        : state.tabs.map((tab) => (idOf(tab) === draftId ? settled : tab));
      const swap = (id: string) => (id === draftId ? fileId : id);
      const next = {
        ...state,
        tabs,
        activeId: swap(state.activeId),
        history: [...new Set(state.history.map(swap))],
      };
      return open && active ? markSeen(next, [action.file.file_id]) : next;
    }
    case "closeTab": {
      if (openTab(action.tabId) === undefined) return state;
      const closed = closePanelTab(
        {
          tabs: state.tabs,
          activeId: state.activeId,
          history: state.history,
        },
        action.tabId,
        idOf
      );
      const next = {
        ...state,
        tabs: closed.tabs,
        history: closed.history.filter(isFilesTab),
      };
      return closed.activeId === null
        ? { ...next, mode: "closed" }
        : { ...next, activeId: closed.activeId };
    }
    case "reorderTab": {
      const tab = openTab(action.tabId);
      const over = openTab(action.overTabId);
      // Only file and document tabs move, among themselves
      return typeof tab === "object" && typeof over === "object"
        ? {
            ...state,
            tabs: movePanelTab(
              state.tabs,
              action.tabId,
              state.tabs.indexOf(over),
              idOf
            ),
          }
        : state;
    }
    case "closePanel":
      return open ? { ...state, mode: "closed" } : state;
    case "hideSources": {
      if (!state.tabs.includes(RIGHT_PANEL_SOURCES_TAB)) return state;
      const tabs = state.tabs.filter((tab) => tab !== RIGHT_PANEL_SOURCES_TAB);
      return open && state.activeId === RIGHT_PANEL_SOURCES_TAB
        ? { ...state, mode: "closed", tabs }
        : { ...state, tabs };
    }
    case "setMode":
      return open ? { ...state, mode: action.mode } : state;
    case "setProportion":
      return { ...state, proportion: action.proportion };
    case "setSearch":
      return { ...state, search: action.search };
    case "setSourcesSearch":
      return { ...state, sourcesSearch: action.search };
    case "setSourcesConnectors":
      return { ...state, sourcesConnectors: action.connectors };
    case "setSourcesUpdated":
      return { ...state, sourcesUpdated: action.updated };
    case "resetSourcesFilters":
      return state.sourcesSearch === "" &&
        state.sourcesConnectors.length === 0 &&
        state.sourcesUpdated === null
        ? state
        : {
            ...state,
            sourcesSearch: "",
            sourcesConnectors: [],
            sourcesUpdated: null,
          };
    case "initializeSeen":
      return state.seenInitialized
        ? state
        : { ...markSeen(state, action.fileIds), seenInitialized: true };
    case "markSeen":
      return markSeen(state, [action.fileId]);
  }
}

const storedFileTabSchema = yup.object({
  pinned: yup.boolean().defined(),
  file: yup
    .object({
      file_id: yup.string().defined(),
      name: yup.string().defined(),
      title: yup.string().nullable().defined(),
      path: yup.string().defined(),
      display_path: yup.string().defined(),
      size: yup.number().defined(),
      mime_type: yup.string().defined(),
      artifact_id: yup.string().nullable().defined(),
      version: yup.number().nullable().defined(),
      chat_id: yup.string().nullable(),
      thumbnail_file_id: yup.string().nullable().defined(),
    })
    .defined(),
});

const storedDocumentTabSchema = yup.object({
  document: yup
    .object({
      document_id: yup.string().defined(),
      semantic_identifier: yup.string().nullable().defined(),
      file_id: yup.string().nullable(),
    })
    .defined(),
});

export const storedSourcesMessageSchema = yup.object({
  sourcesMessageId: yup.number().integer().defined(),
});

/**
 * The panel that session storage holds for a chat: its width, mode, tabs
 * without the browser, active tab and history. Malformed values are dropped.
 * A stored active tab that is not restored, such as the browser, gives way to
 * the last shown Files tab, else the first tab, else a closed panel.
 */
export function parseStoredRightPanel(
  // oxlint-disable-next-line anti-slop/no-unknown-parameters -- Parses untrusted browser storage at the I/O boundary.
  stored: unknown
): Partial<ChatRightPanelState> {
  if (typeof stored !== "object" || stored === null) return {};
  const proportion =
    "proportion" in stored &&
    typeof stored.proportion === "number" &&
    stored.proportion > 0 &&
    stored.proportion < 1
      ? stored.proportion
      : INITIAL_RIGHT_PANEL.proportion;
  const tabs = (
    "tabs" in stored && Array.isArray(stored.tabs) ? stored.tabs : []
  )
    // oxlint-disable-next-line anti-slop/no-unknown-parameters -- Parses untrusted browser storage at the I/O boundary.
    .flatMap((tab: unknown): ChatPanelTab[] => {
      if (tab === RIGHT_PANEL_FILES_TAB || tab === RIGHT_PANEL_SOURCES_TAB)
        return [tab];
      // Only the validated fields, so a stray field cannot pick the other kind
      if (storedFileTabSchema.isValidSync(tab, { strict: true }))
        return [{ file: tab.file, pinned: tab.pinned }];
      if (storedDocumentTabSchema.isValidSync(tab, { strict: true }))
        return [{ document: tab.document }];
      return [];
    });
  const tabIds = tabs.map(idOf);
  // The history holds only open Files tabs
  const history = (
    "history" in stored && Array.isArray(stored.history) ? stored.history : []
  ).filter(
    (id: unknown): id is string =>
      typeof id === "string" &&
      id !== RIGHT_PANEL_SOURCES_TAB &&
      tabIds.includes(id)
  );
  const activeId =
    "activeId" in stored &&
    typeof stored.activeId === "string" &&
    tabIds.includes(stored.activeId)
      ? stored.activeId
      : (history[0] ?? tabIds[0]);
  const mode =
    "mode" in stored &&
    (stored.mode === "medium" || stored.mode === "full") &&
    activeId !== undefined
      ? stored.mode
      : "closed";
  return {
    proportion,
    mode,
    tabs,
    history,
    activeId: activeId ?? INITIAL_RIGHT_PANEL.activeId,
  };
}

/**
 * Opens a reply card's or an artifact link's file in its artifact's tab. The
 * tab is pinned to the file's version when `pinVersion` is set (a link that
 * names a version) or the chat's `files` hold a newer one; else it follows
 * the newest version. A card saved without an artifact whose file `files`
 * list opens the listed file, so the card and the file's tile share one tab.
 */
export function openCardFileAction(
  file: PublishedFile,
  files: readonly PublishedFile[],
  pinVersion = false
): ChatRightPanelAction {
  const opened =
    (file.artifact_id === null &&
      files.find((listed) => listed.file_id === file.file_id)) ||
    file;
  return {
    type: "openFile",
    file: opened,
    pinned: pinVersion || newestVersion(opened, files) !== opened,
  };
}

/** Whether the panel shows Sources, the browser, or a Files tab. */
export function showsSources(state: ChatRightPanelState): boolean {
  return state.mode !== "closed" && state.activeId === RIGHT_PANEL_SOURCES_TAB;
}
export function showsFiles(state: ChatRightPanelState): boolean {
  return state.mode !== "closed" && isFilesTab(state.activeId);
}
