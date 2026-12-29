"use client";

import { getLatestMessageChain } from "@/app/app/services/messageTree";
import {
  memo,
  type ReactNode,
  useCallback,
  useContext,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { createPortal } from "react-dom";
import { useTranslations } from "next-intl";
import { Button } from "@opal/components";
import { Section, toast } from "@opal/layouts";
import {
  SvgAgent,
  SvgFiles,
  SvgGlobe,
  SvgSearchMenu,
  SvgPanelRight,
} from "@opal/icons";
import { cn, richNodes } from "@opal/utils";
import type { PublishedFile } from "@/app/app/services/streamingModels";
import {
  currentRightPanel,
  useChatSessionStore,
  useCurrentChatState,
  useCurrentRightPanelState,
} from "@/app/app/stores/useChatSessionStore";
import {
  publishedFilesOf,
  useOnToolRequestArrived,
  usePublishedFiles,
  useWaitingToolRequests,
} from "@/lib/chat/hooks";
import { reloadChatPublishedFiles } from "@/lib/chat/pagedSession";
import {
  artifactKey,
  filesSharingALabel,
  newestVersion,
  publishedFileLabel,
  publishedFilePath,
} from "@/lib/chat/publishedFiles";
import {
  RIGHT_PANEL_BROWSER_TAB,
  RIGHT_PANEL_FILES_TAB,
  RIGHT_PANEL_SOURCES_TAB,
  openCardFileAction,
  contentTabId,
  isDocumentTab,
  isDraftTab,
  isFileTab,
  type ChatRightPanelAction,
  type ChatRightPanelState,
} from "@/lib/chat/rightPanel";
import {
  OUTPUT_PANEL_HEADER_CONTROL_WIDTH,
  PANEL_TOGGLE_RESERVE_VAR,
} from "@/lib/outputPanel/layout";
import { retainedFileViewers } from "@/lib/outputPanel/tabs";
import { useFollowedLibraryFile } from "@/lib/library/live/hooks";
import { documentFileId } from "@/lib/search/utils";
import { getFileIcon } from "@/lib/utils";
import { useSettings } from "@/lib/settings/hooks";
import { useIncognito } from "@/providers/IncognitoProvider";
import { PreviewActionsSlotContext } from "@/sections/file-preview/FloatingFooter";
import { AppWorkspaceElementsContext } from "@/layouts/chromes/AppWorkspace";
import { OutputPanelLayout } from "@/sections/output-panel/OutputPanelLayout";
import {
  PanelTabStrip,
  panelContentDomId,
  panelTabDomId,
  type PanelTabItem,
} from "@/sections/output-panel/PanelTabStrip";
import {
  PanelResizeHandle,
  PanelSizeButton,
  useOutputPanelWorkspace,
} from "@/sections/output-panel/PanelResize";
import { PanelUrlBar } from "@/sections/output-panel/PanelUrlBar";
import { SidePanel } from "@/sections/side-panel/SidePanel";
import {
  DocumentDraftPreview,
  PublishedFilePreview,
  PublishedFilesGrid,
} from "@/sections/chat/PublishedFileViews";
import {
  OpenInLibraryButton,
  SaveToLibraryButton,
  PanelFileLocation,
} from "@/sections/library/LibraryChatItems";
import { type PublishedFilesPanel } from "@/lib/chat/filesPanel";
import { BrowserPanel } from "@/sections/chat/browser/BrowserPanel";
import {
  useChatBrowserTabs,
  useChromeBrowserState,
} from "@/lib/chat/browser/hooks";

const NO_FILES: PublishedFile[] = [];

interface ChatRightPanelProps {
  sessionId: string | null;
  open: boolean;
  state: ChatRightPanelState;
  dispatch: (action: ChatRightPanelAction) => void;
  // The newest version of each artifact, newest artifact first
  files: PublishedFile[];
  // False while the chat loads, before `files` holds its files
  filesLoaded?: boolean;
  // The Sources tab's content; `hasSources` says whether it has any
  sources: ReactNode;
  hasSources: boolean;
  // Loads the chat's file list again; rejects when the load fails
  reloadFiles: () => Promise<void>;
  // The "+" menu offers the chat's browser
  browserAvailable?: boolean;
  // The "+" menu offers the user's own Chrome
  chromeAvailable?: boolean;
  // The turns that this view saw start
  turnCount?: number;
  // A sent turn that the server has not accepted yet: no Chrome is bound
  // for it, so a read now does not decide its browser
  turnPending?: boolean;
  // The user message of the latest turn
  lastUserNodeId?: number | null;
  // A new approval or question of the chat closes a panel that covers it
  closesForNewRequests?: boolean;
  // The shown file follows versions that other chats save
  followsNewerVersions?: boolean;
}

/**
 * The chat's right panel, built from the output panel:
 * a tab strip with the Files list, Sources, a tab per page of the chat's
 * browser and a tab per open file or document, in the order that they
 * opened, a URL bar, and the active tab's content, beside the page at a
 * width the user can drag, or over it at full size. On a workspace too
 * narrow for both it covers the page. A toggle at the workspace's top end, over the chat's header or
 * the open panel, opens and closes it; a chat shows it with or without files.
 * In the DOM, the toggle comes before the page while the panel is closed,
 * and before the panel's tabs while it is open, so keyboard order follows
 * what the user sees. Escape leaves full screen, then closes the active
 * file's tab, back on its tile, or document's tab, then closes the panel.
 */
export const ChatRightPanel = memo(function ChatRightPanel({
  sessionId,
  open,
  state,
  dispatch,
  files,
  filesLoaded = true,
  sources,
  hasSources,
  reloadFiles,
  browserAvailable = false,
  chromeAvailable = false,
  turnCount = 0,
  turnPending = false,
  lastUserNodeId = null,
  closesForNewRequests = false,
  followsNewerVersions = false,
}: ChatRightPanelProps) {
  const t = useTranslations("chat.rightPanel");
  const activeFileTab = state.tabs
    .filter(isFileTab)
    .find((tab) => contentTabId(tab) === state.activeId);
  const newerVersion = useFollowedLibraryFile(
    followsNewerVersions && open ? (activeFileTab ?? null) : null,
    files,
    sessionId
  );
  // A tab keeps the newest version that it followed while active, so a
  // switch to another tab does not send its preview back to an older one.
  const [followed, setFollowed] = useState<{
    sessionId: string | null;
    files: PublishedFile[];
  }>({ sessionId, files: [] });
  const followedFiles =
    followed.sessionId === sessionId ? followed.files : NO_FILES;
  if (
    newerVersion &&
    !followedFiles.some((file) => file.file_id === newerVersion.file_id)
  )
    setFollowed({
      sessionId,
      files: [
        ...followedFiles.filter(
          (file) => artifactKey(file) !== artifactKey(newerVersion)
        ),
        newerVersion,
      ],
    });
  const knownVersions = useMemo(
    () => [...files, ...followedFiles, ...(newerVersion ? [newerVersion] : [])],
    [files, followedFiles, newerVersion]
  );
  // The file and document tabs, in strip order: each tab's strip item and the
  // chat file that its preview loads. A file tab shows its artifact's newest
  // version, or when pinned the version it opened with, under the name that
  // the list gives the artifact.
  const contentTabs = useMemo(() => {
    const fileTabs = new Map(
      state.tabs.flatMap((tab) => {
        if (!isFileTab(tab)) return [];
        const { file, pinned } = tab;
        const newest = newestVersion(file, knownVersions);
        const version = pinned ? file : newest;
        const name =
          files.find((listed) => artifactKey(listed) === artifactKey(file))
            ?.name ?? file.name;
        return [
          [
            contentTabId(tab),
            {
              file: version.name === name ? version : { ...version, name },
              newest,
              pinned,
            },
          ] as const,
        ];
      })
    );
    const sharingALabel = filesSharingALabel(
      [...fileTabs.values()].map((tab) => tab.file)
    );
    return state.tabs.flatMap(
      (
        tab
      ): {
        id: string;
        item: PanelTabItem;
        preview: Pick<PublishedFile, "file_id" | "name" | "title">;
        file?: PublishedFile;
        draft?: { id: string; name: string };
        pinned: boolean;
      }[] => {
        if (typeof tab === "string") return [];
        const id = contentTabId(tab);
        if (isDraftTab(tab)) {
          const { name } = tab.draft;
          return [
            {
              id,
              item: { id, label: name, icon: getFileIcon(name), movable: true },
              preview: { file_id: id, name, title: null },
              draft: tab.draft,
              pinned: false,
            },
          ];
        }
        if (isDocumentTab(tab)) {
          const name =
            tab.document.semantic_identifier || tab.document.document_id;
          return [
            {
              id,
              item: { id, label: name, icon: getFileIcon(name), movable: true },
              preview: {
                file_id: documentFileId(tab.document),
                name,
                title: null,
              },
              pinned: false,
            },
          ];
        }
        const fileTab = fileTabs.get(id);
        if (!fileTab) return [];
        const { file, newest, pinned } = fileTab;
        const name = sharingALabel.has(file.file_id)
          ? publishedFilePath(file)
          : publishedFileLabel(file);
        const values = {
          name,
          version: file.version ?? 1,
          latest: newest.version ?? 1,
        };
        return [
          {
            id,
            item: {
              id,
              icon: getFileIcon(file.name),
              movable: true,
              ...(newest.file_id === file.file_id
                ? { label: name }
                : {
                    label: t.markup("fileTab.olderVersion", {
                      ...values,
                      isolate: (chunks) => chunks,
                    }),
                    content: richNodes(
                      t.rich("fileTab.olderVersion", {
                        ...values,
                        isolate: (chunks) => <bdi>{chunks}</bdi>,
                      })
                    ),
                  }),
            },
            preview: file,
            file,
            pinned,
          },
        ];
      }
    );
  }, [state.tabs, files, knownVersions, t]);
  const contentById = new Map(contentTabs.map((tab) => [tab.id, tab]));

  const showFilesList = useCallback(
    () => dispatch({ type: "showTab", tabId: RIGHT_PANEL_FILES_TAB }),
    [dispatch]
  );
  const insideChangeRef = useRef(false);
  const browserOpen = state.tabs.includes(RIGHT_PANEL_BROWSER_TAB);
  // While the chat uses the user's Chrome, the agent's browser calls go to
  // Chrome, so the panel opens no sandbox browser for them
  const chrome = useChromeBrowserState(
    chromeAvailable ? sessionId : null,
    false
  );
  // A refused refresh (4xx) ends the access; a transient failure keeps it
  const status = chrome.error?.status ?? 0;
  const refused = status >= 400 && status < 500;
  // The server returns no expired grant. The running turn uses Chrome when
  // it has access, or when the switch is on and no Chrome is connected (its
  // calls ask the user to connect). A switch turned on while Chrome is
  // connected binds at the next turn, so the running sandbox turn stays.
  const chromeShared =
    !refused &&
    (!!chrome.data?.grant ||
      (chrome.data?.use_chrome === true &&
        chrome.data.installations.length === 0));
  // A turn picks its browser when it starts, so a sandbox browser open before
  // the share stays until the next turn. The chat and turn of the open
  // sandbox browser, once a fresh read finds no share.
  const turnKey = `${sessionId}:${turnCount}:${lastUserNodeId}`;
  const [sandboxTurn, setSandboxTurn] = useState<string | null>(null);
  if (!browserOpen && sandboxTurn !== null) setSandboxTurn(null);
  const redirectBrowser = chromeShared && sandboxTurn !== turnKey;
  const refreshChrome = chrome.mutate;
  useEffect(() => {
    if (!browserOpen || chromeShared || sandboxTurn === turnKey) return;
    // A turn binds Chrome as it starts, before the panel's next poll
    let live = true;
    void refreshChrome().then(
      (data) => {
        if (
          live &&
          !turnPending &&
          !data?.grant &&
          !(data?.use_chrome === true && data.installations.length === 0)
        )
          setSandboxTurn(turnKey);
      },
      () => {}
    );
    return () => {
      live = false;
    };
  }, [
    browserOpen,
    chromeShared,
    sandboxTurn,
    turnKey,
    turnPending,
    refreshChrome,
  ]);
  const browser = useChatBrowserTabs({
    sessionId,
    open,
    available: browserAvailable,
    state: redirectBrowser
      ? {
          ...state,
          tabs: state.tabs.filter((tab) => tab !== RIGHT_PANEL_BROWSER_TAB),
        }
      : state,
    dispatch,
    onInsideChange: () => {
      insideChangeRef.current = true;
    },
  });
  const closeBrowser = browser.closeTab;
  useEffect(() => {
    if (!redirectBrowser || !browserOpen) return;
    // The browser's close also drops pages queued for the sandbox
    closeBrowser(RIGHT_PANEL_BROWSER_TAB);
  }, [redirectBrowser, browserOpen, closeBrowser]);
  const shown =
    state.activeId === RIGHT_PANEL_SOURCES_TAB ||
    contentById.has(state.activeId)
      ? state.activeId
      : browser.shown
        ? browser.tabId
        : RIGHT_PANEL_FILES_TAB;
  const shownContent = contentById.get(shown);
  const shownFile = shownContent?.file;
  const shownPinned = shownContent?.pinned ?? false;
  const shownPreviewId = shownContent?.preview.file_id;
  // The strip follows the panel's tab order. The open browser shows a tab
  // per page in its place, as T3 Code lists its browser tabs among its other
  // tabs: a globe, the page's title or host, a close button. Only content
  // tabs (files and documents) move.
  const tabs = state.tabs.flatMap((tab): PanelTabItem[] => {
    if (tab === RIGHT_PANEL_FILES_TAB)
      return [
        {
          id: RIGHT_PANEL_FILES_TAB,
          label: t("filesTab.label"),
          icon: SvgFiles,
          movable: false,
        },
      ];
    if (tab === RIGHT_PANEL_SOURCES_TAB)
      return [
        {
          id: RIGHT_PANEL_SOURCES_TAB,
          label: t("sourcesTab.label"),
          icon: SvgSearchMenu,
          movable: false,
        },
      ];
    if (tab === RIGHT_PANEL_BROWSER_TAB)
      return browser.tabs.map(
        (page): PanelTabItem => ({
          id: page.id,
          label: page.title ?? t("browserTab.label"),
          // The agent's pages show its icon; the user's pages, a globe
          icon: page.agent ? SvgAgent : SvgGlobe,
          movable: false,
        })
      );
    const item = contentById.get(contentTabId(tab))?.item;
    return item ? [item] : [];
  });
  const retainedTabs = new Set(
    retainedFileViewers(
      [shown, ...state.history].filter((tabId) => contentById.has(tabId))
    )
  );

  const workspace = useContext(AppWorkspaceElementsContext);
  if (!workspace)
    throw new Error("The chat's right panel needs the app chrome's workspace");
  const toggleRef = useRef<HTMLElement>(null);
  const full = state.mode === "full";
  const layout = useOutputPanelWorkspace({
    workspaceRef: workspace.workspace,
    pageRef: workspace.page,
    coverFocusRef: toggleRef,
    // The host can hide a panel whose state is open, such as Sources
    // without retrieval
    mode: open ? state.mode : "closed",
    proportion: state.proportion,
    onResize: (proportion) => dispatch({ type: "setProportion", proportion }),
    onRestore: useCallback(
      () => dispatch({ type: "setMode", mode: "medium" }),
      [dispatch]
    ),
    sessionId,
  });

  // Files listed when the panel first shows the Files list or a file count
  // as seen
  const { seenFileIds, seenInitialized } = state;
  const showsFiles = shown === RIGHT_PANEL_FILES_TAB || shownFile !== undefined;
  useEffect(() => {
    if (filesLoaded && open && showsFiles && !seenInitialized)
      dispatch({
        type: "initializeSeen",
        fileIds: files.map((file) => file.file_id),
      });
  }, [filesLoaded, open, showsFiles, seenInitialized, files, dispatch]);
  const shownFileId = open ? shownFile?.file_id : undefined;
  useEffect(() => {
    if (shownFileId !== undefined && !seenFileIds.includes(shownFileId))
      dispatch({ type: "markSeen", fileId: shownFileId });
  }, [shownFileId, seenFileIds, dispatch]);
  const unseenFileIds = useMemo(
    () =>
      seenInitialized
        ? files
            .map((file) => file.file_id)
            .filter((fileId) => !seenFileIds.includes(fileId))
        : [],
    [files, seenFileIds, seenInitialized]
  );

  // Focus moves when an opening comes from outside the panel (a card, a
  // citation control, the panel toggle) or a tile opens a file: to the
  // file's or document's preview, else to the active tab. A card that opens
  // another version of the shown artifact counts as an opening; a new
  // version that an unpinned tab follows does not. A switch in the tab strip leaves focus
  // where it is. Escape on a file goes back to its tile.
  const bodyRef = useRef<HTMLDivElement>(null);
  const returnFocusRef = useRef<string | null>(null);
  const shownRef = useRef({
    open,
    shown,
    browser: browser.shown,
    fileId: shownFile?.file_id,
    pinned: shownPinned,
  });
  const { dragging } = layout;
  useEffect(() => {
    const previous = shownRef.current;
    shownRef.current = {
      open,
      shown,
      browser: browser.shown,
      fileId: shownFile?.file_id,
      pinned: shownPinned,
    };
    const inside = insideChangeRef.current;
    insideChangeRef.current = false;
    // A move between the browser's tabs, such as to a page that the agent
    // opens, leaves focus where it is
    if (open && previous.open && previous.browser && browser.shown) {
      returnFocusRef.current = null;
      // The tab that stands for the browser goes when the pages come; the
      // focus it had goes to the shown page's tab
      if (
        previous.shown === RIGHT_PANEL_BROWSER_TAB &&
        shown !== RIGHT_PANEL_BROWSER_TAB &&
        document.activeElement === document.body
      )
        document
          .getElementById(panelTabDomId(shown))
          ?.focus({ preventScroll: true });
      return;
    }
    // The tile to go back to only counts when the Files list comes next
    const returnTo = returnFocusRef.current;
    returnFocusRef.current = null;
    if (
      !open ||
      (previous.open &&
        previous.shown === shown &&
        (previous.fileId === shownFile?.file_id ||
          (!previous.pinned && !shownPinned)))
    )
      return;
    const body = bodyRef.current;
    if (!body) return;
    // Without its tile, such as for a file the list leaves out or a tile the
    // search hides, focus goes to the Files tab
    if (returnTo !== null && shown === RIGHT_PANEL_FILES_TAB) {
      (
        body.querySelector<HTMLElement>(
          `[data-published-file="${CSS.escape(returnTo)}"] [role="button"]`
        ) ?? document.getElementById(panelTabDomId(shown))
      )?.focus({ preventScroll: true });
      return;
    }
    if (inside) return;
    const target =
      shownPreviewId !== undefined
        ? document
            .getElementById(panelContentDomId(shown))
            ?.querySelector<HTMLElement>(
              `[data-published-preview="${CSS.escape(shownPreviewId)}"]`
            )
        : document.getElementById(panelTabDomId(shown));
    // A draft's preview takes no focus, so its tab does.
    if (!isTyping())
      (target ?? document.getElementById(panelTabDomId(shown)))?.focus({
        preventScroll: true,
      });
  }, [open, shown, browser.shown, shownFile, shownPinned, shownPreviewId]);

  const selectTab = (tabId: string) => {
    insideChangeRef.current = true;
    if (!browser.selectTab(tabId)) dispatch({ type: "showTab", tabId });
  };
  const closeTab = (tabId: string) => {
    if (!browser.closeTab(tabId)) dispatch({ type: "closeTab", tabId });
  };

  // A tile shows the newest version, so its tab follows the newest
  const openFile = useCallback(
    (file: PublishedFile) =>
      dispatch({ type: "openFile", file, pinned: false }),
    [dispatch]
  );
  const escape = () => {
    if (!shownContent) {
      dispatch({ type: "closePanel" });
      return;
    }
    if (shownFile) returnFocusRef.current = artifactKey(shownFile);
    closeTab(shown);
  };

  // Reload loads the file list; an open file's tab keeps showing its file.
  // The button is off while the reload runs.
  const [reloading, setReloading] = useState(false);
  const [actionsSlot, setActionsSlot] = useState<HTMLElement | null>(null);
  const reload = async () => {
    setReloading(true);
    try {
      await reloadFiles();
    } catch (error) {
      console.error("Failed to reload the chat's files", { sessionId, error });
      toast.error(t("reloadButton.error"));
    } finally {
      setReloading(false);
    }
  };

  const closedByToggleRef = useRef(false);
  // The open panel holds the toggle, so the page needs no room for it
  useLayoutEffect(() => {
    const page = workspace.page.current;
    if (!open || !page) return;
    page.style.setProperty(PANEL_TOGGLE_RESERVE_VAR, "0px");
    return () => {
      page.style.removeProperty(PANEL_TOGGLE_RESERVE_VAR);
    };
  }, [open, workspace.page]);
  const toggle = sessionId !== null && (
    // On the header's button line: its md buttons sit 12px from the top (a
    // flex box, so no line box shifts it), 12px from the end
    <Section width="fit" height="auto" className="absolute end-3 top-3 z-30">
      <Button
        ref={toggleRef}
        icon={SvgPanelRight}
        prominence="tertiary"
        size="md"
        aria-expanded={open}
        // Decides from what the user sees: the host can hide a panel
        // whose state is open, such as Sources without retrieval
        onClick={() => {
          closedByToggleRef.current = open;
          dispatch(open ? { type: "closePanel" } : { type: "showFiles" });
        }}
        tooltip={t("toggleButton.label")}
        aria-label={t("toggleButton.label")}
      />
    </Section>
  );
  const asideRef = useRef<HTMLElement>(null);
  const wasOpenRef = useRef(open);
  useLayoutEffect(() => {
    const wasOpen = wasOpenRef.current;
    wasOpenRef.current = open;
    if (open || !wasOpen) return;
    const closedByToggle = closedByToggleRef.current;
    closedByToggleRef.current = false;
    // Runs after the frame gives focus back to an opener outside the panel
    const focused = document.activeElement;
    if (
      closedByToggle ||
      focused === null ||
      focused === document.body ||
      asideRef.current?.contains(focused)
    )
      toggleRef.current?.focus({ preventScroll: true });
  }, [open]);

  const query = state.search.trim().toLocaleLowerCase();
  const listed = useMemo(
    () =>
      query
        ? files.filter((file) =>
            [publishedFileLabel(file), file.name, publishedFilePath(file)].some(
              (text) => text.toLocaleLowerCase().includes(query)
            )
          )
        : files,
    [files, query]
  );

  return (
    <>
      {closesForNewRequests && open && layout.narrow && (
        <CloseOnNewRequest key={sessionId ?? ""} dispatch={dispatch} />
      )}
      <SidePanel
        open={open}
        onEscape={escape}
        // The page keeps the medium reserve while the panel is full, so a
        // change of size moves only the panel's edge
        reserve={layout.narrow ? 0 : layout.mediumWidth}
        covers={layout.covers}
        focusOnOpen={false}
        shows={shown}
      >
        <aside
          ref={asideRef}
          aria-label={
            shown === RIGHT_PANEL_SOURCES_TAB
              ? t("sourcesTab.label")
              : browser.shown
                ? t("browserTab.label")
                : shownContent && !shownFile
                  ? shownContent.preview.name
                  : t("filesTab.label")
          }
          className="relative h-full w-full bg-background-tint-01 border-s"
        >
          {open && toggle}
          <OutputPanelLayout
            headerControlWidth={OUTPUT_PANEL_HEADER_CONTROL_WIDTH}
            tabStrip={
              <PanelTabStrip
                tabs={tabs}
                activeTabId={shown}
                onSelect={selectTab}
                onClose={(tabId) => {
                  insideChangeRef.current = true;
                  closeTab(tabId);
                }}
                onReorder={(tabId, index) => {
                  // Only content tabs move, among themselves
                  const over = tabs[index];
                  if (!over) return;
                  dispatch({ type: "reorderTab", tabId, overTabId: over.id });
                }}
                menuItems={[
                  {
                    kind: "action",
                    id: RIGHT_PANEL_FILES_TAB,
                    title: t("filesTab.label"),
                    icon: SvgFiles,
                    onSelect: showFilesList,
                  },
                  ...(browserAvailable && !chromeShared && sessionId !== null
                    ? [
                        {
                          kind: "action" as const,
                          id: RIGHT_PANEL_BROWSER_TAB,
                          title: t("browserTab.label"),
                          icon: SvgGlobe,
                          onSelect: () => {
                            insideChangeRef.current = true;
                            browser.openPage();
                          },
                        },
                      ]
                    : []),
                  ...(hasSources
                    ? [
                        {
                          kind: "action" as const,
                          id: RIGHT_PANEL_SOURCES_TAB,
                          title: t("sourcesTab.label"),
                          icon: SvgSearchMenu,
                          onSelect: () =>
                            dispatch({
                              type: "showTab",
                              tabId: RIGHT_PANEL_SOURCES_TAB,
                            }),
                        },
                      ]
                    : []),
                ]}
              />
            }
            toolbar={
              // Reload before the search or the file's path. Sources has a
              // search; the Browser has its own URL bar.
              shown === RIGHT_PANEL_SOURCES_TAB ? (
                <PanelUrlBar
                  searchValue={state.sourcesSearch}
                  onSearchChange={(search) =>
                    dispatch({ type: "setSourcesSearch", search })
                  }
                  placeholder={t("sourcesTab.search.placeholder")}
                />
              ) : browser.shown ? null : (
                // The Files list has the search and a reload of the list. A
                // file tab shows where the file is, "Open in Library" for a
                // Library file or "Save to Library" for a file that only the
                // chat holds, and its download; a document tab, its name.
                <PanelUrlBar
                  displayUrl={shownContent?.preview.name}
                  location={
                    shownFile ? (
                      <PanelFileLocation file={shownFile} />
                    ) : undefined
                  }
                  searchValue={state.search}
                  onSearchChange={
                    shownContent
                      ? undefined
                      : (search) => dispatch({ type: "setSearch", search })
                  }
                  placeholder={t("filesTab.search.placeholder")}
                  refresh={
                    shownContent
                      ? undefined
                      : {
                          label: t("reloadButton.label"),
                          onRefresh: () => void reload(),
                          isRefreshing: false,
                          isUserRefreshing: reloading,
                        }
                  }
                >
                  {shownFile && (
                    <OpenInLibraryButton
                      file={shownFile}
                      version={shownPinned ? shownFile.version : null}
                    />
                  )}
                  {shownFile && <SaveToLibraryButton file={shownFile} />}
                  {shownContent && <div ref={setActionsSlot} />}
                </PanelUrlBar>
              )
            }
          >
            <div ref={bodyRef} className="absolute inset-0">
              {shown === RIGHT_PANEL_FILES_TAB && (
                <div
                  id={panelContentDomId(shown)}
                  role="tabpanel"
                  aria-labelledby={panelTabDomId(shown)}
                  className="absolute inset-0"
                >
                  <PublishedFilesGrid
                    files={listed}
                    emptyLabel={
                      query ? t("filesTab.search.empty") : t("filesTab.empty")
                    }
                    unseenFileIds={unseenFileIds}
                    onOpen={openFile}
                  />
                </div>
              )}
              {shown === RIGHT_PANEL_SOURCES_TAB && (
                <div
                  id={panelContentDomId(shown)}
                  role="tabpanel"
                  aria-labelledby={panelTabDomId(shown)}
                  className="absolute inset-0"
                >
                  {sources}
                </div>
              )}
              {[
                ...(browser.sessionId === null
                  ? []
                  : [
                      {
                        // One view for all the browser's tabs, mounted while
                        // the browser is open: a switch of tabs keeps its
                        // connection
                        key: RIGHT_PANEL_BROWSER_TAB,
                        id: browser.tabId,
                        visible: open && browser.shown,
                        content: (
                          <BrowserPanel
                            key={browser.sessionId}
                            sessionId={browser.sessionId}
                            stream={browser.stream}
                          />
                        ),
                      },
                    ]),
                ...contentTabs
                  .filter((tab) => retainedTabs.has(tab.id))
                  .map((tab) => {
                    const visible = open && tab.id === shown;
                    return {
                      key: tab.id,
                      id: tab.id,
                      visible,
                      content: (
                        <PreviewActionsSlotContext.Provider
                          value={visible ? actionsSlot : null}
                        >
                          {tab.draft ? (
                            <DocumentDraftPreview
                              id={tab.draft.id}
                              name={tab.draft.name}
                            />
                          ) : (
                            <PublishedFilePreview file={tab.preview} />
                          )}
                        </PreviewActionsSlotContext.Provider>
                      ),
                    };
                  }),
              ].map(({ key, id, visible, content }) => (
                <div
                  key={key}
                  id={panelContentDomId(id)}
                  role="tabpanel"
                  aria-labelledby={panelTabDomId(id)}
                  aria-hidden={!visible}
                  inert={!visible}
                  // A hidden tab keeps its state and scroll but leaves
                  // layout, so a change of width does not reach it.
                  // `invisible` hides it where content-visibility is
                  // unsupported.
                  className={cn(
                    "absolute inset-0",
                    !visible &&
                      "invisible pointer-events-none [content-visibility:hidden]"
                  )}
                >
                  {content}
                </div>
              ))}
            </div>
          </OutputPanelLayout>
          <Section
            width="fit"
            height="auto"
            className="absolute end-10.5 top-3"
          >
            {!layout.narrow && (
              <PanelSizeButton
                full={full}
                expandLabel={t("expandButton.label")}
                restoreLabel={t("restoreButton.label")}
                onToggle={() =>
                  dispatch({
                    type: "setMode",
                    mode: full ? "medium" : "full",
                  })
                }
              />
            )}
          </Section>
          {dragging && (
            // Over the content, so the pointer hovers nothing in it
            <div className="absolute inset-0 z-40 cursor-col-resize" />
          )}
          {!layout.narrow && (
            // Inside the panel's first 8px, so no edge clips it
            <PanelResizeHandle
              label={t("resizeHandle.label")}
              workspaceWidth={layout.workspaceWidth}
              mediumWidth={layout.mediumWidth}
              active={open && !full}
              insetInlineEnd="calc(100% - 8px)"
              transitions={false}
              handleProps={layout.handleProps}
            />
          )}
        </aside>
      </SidePanel>
      {!open &&
        workspace.panelToggleSlot !== null &&
        createPortal(toggle, workspace.panelToggleSlot)}
    </>
  );
});

interface CurrentChatRightPanelProps {
  open: boolean;
  sources: ReactNode;
  hasSources: boolean;
}

/**
 * The open chat's right panel, with its state kept per chat session in the
 * store, so that coming back to a chat restores it. The page places it in the
 * app chrome's right panel slot, as a memoized element: a change of the
 * panel's state renders only the panel, not the app chrome.
 */
export function CurrentChatRightPanel(props: CurrentChatRightPanelProps) {
  const sessionId = useChatSessionStore((store) => store.currentSessionId);
  const state = useCurrentRightPanelState();
  const dispatch = useChatSessionStore.getState().updateCurrentRightPanel;
  const files = usePublishedFiles("current");
  const filesLoaded = useChatSessionStore(
    (store) =>
      store.sessions.get(store.currentSessionId ?? "")?.incognito !== undefined
  );
  const { incognitoEnabled } = useIncognito();
  const settings = useSettings();
  const browserAvailable =
    (settings.chat_browser_available ?? false) && !incognitoEnabled;
  const chromeAvailable =
    (settings.chrome_browser_available ?? false) && !incognitoEnabled;
  const reloadFiles = useCallback(async () => {
    if (sessionId !== null) await reloadChatPublishedFiles(sessionId);
  }, [sessionId]);
  // A send moves the chat out of "input": a turn starts
  const chatState = useCurrentChatState();
  const [turnCount, setTurnCount] = useState(0);
  // A queued turn can start while the chat streams on; its user message
  // still tells it apart
  const lastUserNodeId = useChatSessionStore((store) => {
    const tree = store.sessions.get(store.currentSessionId ?? "")?.messageTree;
    if (!tree) return null;
    const chain = getLatestMessageChain(tree);
    for (let index = chain.length - 1; index >= 0; index -= 1)
      if (chain[index]?.type === "user") return chain[index]?.nodeId ?? null;
    return null;
  });
  const [lastChatState, setLastChatState] = useState(chatState);
  if (chatState !== lastChatState) {
    setLastChatState(chatState);
    if (lastChatState === "input") setTurnCount(turnCount + 1);
  }
  return (
    <ChatRightPanel
      {...props}
      sessionId={sessionId}
      state={state}
      dispatch={dispatch}
      files={files}
      filesLoaded={filesLoaded}
      reloadFiles={reloadFiles}
      browserAvailable={browserAvailable}
      chromeAvailable={chromeAvailable}
      turnCount={turnCount}
      turnPending={chatState === "loading"}
      lastUserNodeId={lastUserNodeId}
      closesForNewRequests
      followsNewerVersions
    />
  );
}

/**
 * Closes a panel that covers the chat when an approval or a question
 * arrives, so its card in the dock shows. Mounted only while the panel
 * covers the chat, once per chat: the requests that wait when the panel
 * opens, or when the user moves to another chat, do not close it.
 */
function CloseOnNewRequest({
  dispatch,
}: {
  dispatch: (action: ChatRightPanelAction) => void;
}) {
  const waiting = useWaitingToolRequests("dock");
  const blocking = useMemo(
    () => waiting.filter((request) => request.kind !== "offer"),
    [waiting]
  );
  useOnToolRequestArrived(blocking, () => dispatch({ type: "closePanel" }));
  return null;
}

/** An answer can open its file while the person writes the next message: the
 * panel must not take the focus from the text. */
function isTyping(): boolean {
  return (
    document.activeElement?.matches(
      "input, textarea, [contenteditable]:not([contenteditable='false'])"
    ) ?? false
  );
}

/** Opens a published file in the open chat's right panel. */
export function openPublishedFileInChat(
  file: PublishedFile,
  pinVersion = false
): void {
  const store = useChatSessionStore.getState();
  store.updateCurrentRightPanel(
    openCardFileAction(
      file,
      publishedFilesOf(store.sessions.get(store.currentSessionId ?? "")),
      pinVersion
    )
  );
  // The panel moves focus when it shows another file. A card of the file that
  // it shows already, such as one that opened when the answer made it, must
  // too: Escape in the preview closes its tab.
  if (isTyping()) return;
  const { activeId } = currentRightPanel(useChatSessionStore.getState());
  document
    .getElementById(panelContentDomId(activeId))
    ?.querySelector<HTMLElement>(
      `[data-published-preview="${CSS.escape(file.file_id)}"]`
    )
    ?.focus({ preventScroll: true });
}

/** The open chat's right panel, for a reply's file cards. */
export const CHAT_FILES_PANEL: Omit<PublishedFilesPanel, "chatId"> = {
  openFile: openPublishedFileInChat,
  showDraft: ({ id, name, fileId, focus }) => {
    const store = useChatSessionStore.getState();
    const shown =
      name ??
      publishedFilesOf(store.sessions.get(store.currentSessionId ?? "")).find(
        (file) => file.artifact_id === fileId
      )?.name;
    if (!shown) return false;
    store.updateCurrentRightPanel({
      type: "openDraft",
      draft: { id, name: shown },
      background: !focus,
    });
    return true;
  },
  addFile: (file) =>
    useChatSessionStore.getState().updateCurrentRightPanel({
      type: "openFile",
      file,
      pinned: false,
      background: true,
    }),
  settleDraft: (draftId, file) =>
    useChatSessionStore
      .getState()
      .updateCurrentRightPanel({ type: "settleDraft", draftId, file }),
  showFiles: () =>
    useChatSessionStore.getState().updateCurrentRightPanel({
      type: "showTab",
      tabId: RIGHT_PANEL_FILES_TAB,
    }),
};
