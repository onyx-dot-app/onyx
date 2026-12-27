"use client";

import {
  type RefObject,
  useCallback,
  useEffect,
  useEffectEvent,
  useReducer,
  useRef,
  useState,
} from "react";
import useSWR, { type SWRResponse } from "swr";
import { useTranslations } from "next-intl";
import { toast } from "@opal/layouts";
import { SvgDownload } from "@opal/icons";
import { stripBidiControls } from "@onyx-ai/shared/utils";
import { useChatSessionStore } from "@/app/app/stores/useChatSessionStore";
import {
  browserDownloadUrl,
  setChromeSwitch,
  showChromeTab,
  stopChromeShare,
} from "@/lib/chat/browser/api";
import { useNewChatChrome } from "@/lib/chat/browser/chromeChoice";
import {
  RIGHT_PANEL_BROWSER_TAB,
  type ChatRightPanelAction,
  type ChatRightPanelState,
} from "@/lib/chat/rightPanel";
import { downloadFile } from "@/lib/download";
import { errorHandlingFetcher, type FetchError } from "@/lib/fetcher";
import { SWR_KEYS } from "@/lib/swr-keys";
import { fetchWebSocketToken, pageIsFramed } from "@/lib/websocketToken";
import {
  browserPageTitle,
  type BrowserSocketState,
  browserStreamUrl,
  countRunningBrowserPages,
  createBrowserStreamClient,
  createFramePainter,
  type BrowserStreamClient,
} from "@/lib/chat/browser/stream";
import type {
  BrowserConnectionState,
  ChromeBrowserState,
  BrowserDownload,
  BrowserFileChooser,
  BrowserPointer,
  BrowserServerMessage,
  BrowserTab,
  BrowserViewerControl,
  BrowserViewerMessage,
  BrowserViewport,
} from "@/lib/chat/browser/types";

/** The open file picker. After an answer it waits for the service:
 * `fileChooserClosed` ends it, `fileChooserFailed` gives the error and lets
 * the viewer pick again. */
export interface BrowserFileChooserState extends BrowserFileChooser {
  sending: boolean;
  error: string | null;
}

/** What the viewer knows of the chat's browser. */
interface BrowserViewState {
  connection: BrowserConnectionState;
  tabs: BrowserTab[];
  selectedTabId: string | null;
  viewport: BrowserViewport | null;
  // Who drives the selected tab; null until the service says
  control: BrowserViewerControl | null;
  // The viewer took control, but the agent's current action still runs
  controlWaiting: boolean;
  fileChooser: BrowserFileChooserState | null;
  agentPointer: { tab: string | null; pointer: BrowserPointer } | null;
}

const INITIAL_BROWSER_VIEW: BrowserViewState = {
  connection: "connecting",
  tabs: [],
  selectedTabId: null,
  viewport: null,
  control: null,
  controlWaiting: false,
  fileChooser: null,
  agentPointer: null,
};

type BrowserViewAction =
  | { type: "socket"; state: BrowserSocketState }
  | { type: "message"; message: BrowserServerMessage }
  | { type: "answeredFileChooser"; id: string }
  | { type: "reset" }
  | { type: "clear" };

/** The view's state after a socket change or a message. */
function browserViewReducer(
  state: BrowserViewState,
  action: BrowserViewAction
): BrowserViewState {
  switch (action.type) {
    case "socket":
      switch (action.state) {
        case "connecting":
          // Retries stay "disconnected" until the service answers
          return state.connection === "disconnected"
            ? state
            : { ...state, connection: "connecting" };
        case "disconnected":
        case "disabled":
        case "unreachable":
        case "error":
          return {
            ...state,
            connection: action.state,
            control: null,
            controlWaiting: false,
            fileChooser: null,
          };
      }
      return state;
    case "answeredFileChooser":
      return state.fileChooser?.id === action.id
        ? {
            ...state,
            fileChooser: { ...state.fileChooser, sending: true, error: null },
          }
        : state;
    case "clear":
      return INITIAL_BROWSER_VIEW;
    case "reset":
      return {
        ...state,
        connection: "connecting",
        control: null,
        controlWaiting: false,
        fileChooser: null,
      };
    case "message": {
      const { message } = action;
      switch (message.type) {
        case "starting":
          return { ...state, connection: "starting" };
        case "tabs":
          return {
            ...state,
            connection: "live",
            tabs: message.tabs,
            selectedTabId: message.selected,
            fileChooser:
              message.selected === state.selectedTabId
                ? state.fileChooser
                : null,
          };
        case "viewport":
          return {
            ...state,
            viewport: { width: message.width, height: message.height },
          };
        case "control":
          return {
            ...state,
            control: message.controller,
            controlWaiting: message.waiting,
            fileChooser:
              message.controller === "you" ? state.fileChooser : null,
          };
        case "fileChooser":
          // The service offers the same chooser again with each control
          // message: a pending answer and its error stay.
          return {
            ...state,
            fileChooser: {
              id: message.id,
              multiple: message.multiple,
              origin: message.origin,
              sending:
                state.fileChooser?.id === message.id
                  ? state.fileChooser.sending
                  : false,
              error:
                state.fileChooser?.id === message.id
                  ? state.fileChooser.error
                  : null,
            },
          };
        case "fileChooserClosed":
          return state.fileChooser?.id === message.id
            ? { ...state, fileChooser: null }
            : state;
        case "fileChooserFailed":
          return state.fileChooser?.id === message.id
            ? {
                ...state,
                fileChooser: {
                  ...state.fileChooser,
                  sending: false,
                  error: message.message,
                },
              }
            : state;
        case "pointer":
          return {
            ...state,
            agentPointer: {
              tab: state.selectedTabId,
              pointer: {
                phase: message.phase,
                x: message.x,
                y: message.y,
                sequence: message.sequence,
              },
            },
          };
        case "download":
        case "error":
          return state;
      }
    }
  }
}

interface UseBrowserStreamOptions {
  sessionId: string | null;
  // Connects while true and the canvas is mounted; the api_server keeps the
  // VM awake for a viewer
  active: boolean;
  // `sessionId` is the chat whose browser downloaded the file
  onDownload: (download: BrowserDownload, sessionId: string) => void;
  onError: (message: string) => void;
}

export interface BrowserStream {
  state: BrowserViewState;
  canvasRef: RefObject<HTMLCanvasElement | null>;
  hasFrame: boolean;
  send: (message: BrowserViewerMessage) => boolean;
  // Connects again after the connection stopped
  retry: () => void;
  // False when the answer was not sent; the prompt then stays
  answerFileChooser: (id: string, paths: string[]) => boolean;
  // The surface's drop of its queued mouse moves and wheels, which belong
  // to the page that was selected when they were queued
  dropInputRef: RefObject<(() => void) | null>;
}

/**
 * The chat's browser stream while `active`: frames painted on the canvas,
 * the chat's tabs, the control state and the page's prompts. The tabs stay
 * known after the stream stops.
 */
export function useBrowserStream({
  sessionId,
  active,
  onDownload,
  onError,
}: UseBrowserStreamOptions): BrowserStream {
  const [state, dispatch] = useReducer(
    browserViewReducer,
    INITIAL_BROWSER_VIEW
  );
  const [hasFrame, setHasFrame] = useState(false);
  const [viewedSessionId, setViewedSessionId] = useState(sessionId);
  if (viewedSessionId !== sessionId) {
    setViewedSessionId(sessionId);
    dispatch({ type: "clear" });
  }
  const [generation, setGeneration] = useState(0);
  const clientRef = useRef<{
    sessionId: string;
    client: BrowserStreamClient;
  } | null>(null);
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const dropInputRef = useRef<(() => void) | null>(null);

  const download = useEffectEvent(onDownload);
  const error = useEffectEvent(onError);

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!active || sessionId === null || !canvas) return;
    const painter = createFramePainter(canvas, () => setHasFrame(true));
    // Undefined until this connection's first tab list
    let selected: string | null | undefined;
    const client = createBrowserStreamClient({
      url: () => browserViewUrl(sessionId, false),
      events: {
        onState: (socketState) => {
          painter.clear();
          setHasFrame(false);
          dispatch({ type: "socket", state: socketState });
        },
        onFrame: (jpeg) => painter.paint(jpeg),
        onMessage: (message) => {
          if (message.type === "download") download(message, sessionId);
          else if (message.type === "error") error(message.message);
          else if (message.type === "tabs") {
            // The old page's frame stays hidden, and takes no clicks, until
            // the new page's first frame
            if (selected !== undefined && message.selected !== selected) {
              dropInputRef.current?.();
              painter.clear();
              setHasFrame(false);
            }
            selected = message.selected;
          }
          dispatch({ type: "message", message });
        },
      },
    });
    const connection = { sessionId, client };
    clientRef.current = connection;
    return () => {
      painter.stop();
      client.stop();
      if (clientRef.current === connection) clientRef.current = null;
      setHasFrame(false);
      dispatch({ type: "reset" });
    };
  }, [active, sessionId, generation]);

  // Another chat's connection, before its effect stops it, takes nothing
  const send = useCallback(
    (message: BrowserViewerMessage) => {
      const connection = clientRef.current;
      if (connection === null || connection.sessionId !== sessionId)
        return false;
      if (message.type === "selectTab") dropInputRef.current?.();
      return connection.client.send(message);
    },
    [sessionId]
  );
  const retry = useCallback(() => setGeneration((value) => value + 1), []);
  const answerFileChooser = useCallback(
    (id: string, paths: string[]) => {
      if (!send({ type: "fileChooser", id, paths })) return false;
      dispatch({ type: "answeredFileChooser", id });
      return true;
    },
    [send]
  );
  return {
    state,
    canvasRef,
    hasFrame,
    send,
    retry,
    answerFileChooser,
    dropInputRef,
  };
}

/**
 * A view URL of the chat's browser. A page in a frame sends a new one-use
 * token, as its websocket may carry no cookie.
 */
async function browserViewUrl(
  sessionId: string,
  resume: boolean
): Promise<string> {
  const token = pageIsFramed() ? await fetchWebSocketToken() : null;
  return browserStreamUrl(sessionId, window.location, token, resume);
}

// A browser page's tab in the panel; the browser selects the shown page
function browserPageTab(pageId: string): string {
  return `${RIGHT_PANEL_BROWSER_TAB}:${pageId}`;
}

interface UseChatBrowserTabsOptions {
  sessionId: string | null;
  open: boolean;
  // The user may use the chat's browser
  available: boolean;
  state: ChatRightPanelState;
  dispatch: (action: ChatRightPanelAction) => void;
  // Called before the hook changes the panel's tab itself
  onInsideChange: () => void;
}

export interface ChatBrowserTab {
  id: string;
  // The page's title or host. Null for a page with neither, and for the tab
  // that stands for the browser until the stream lists its pages.
  title: string | null;
  agent: boolean;
}

export interface ChatBrowserTabs {
  stream: BrowserStream;
  // The chat whose browser is open in the panel
  sessionId: string | null;
  // The browser is the panel's active tab
  shown: boolean;
  // The tab of the page that the browser shows
  tabId: string;
  tabs: ChatBrowserTab[];
  // False when `tabId` is not a page of the browser
  selectTab: (tabId: string) => boolean;
  // False when the tab is not the browser's, for the panel to close itself
  closeTab: (tabId: string) => boolean;
  // As T3 Code's "+" menu: each opening adds a new page and shows it
  openPage: () => void;
}

/**
 * The chat's browser in the right panel: its stream while the panel is open
 * on a chat whose browser is open, a tab per page of the browser, and the
 * toasts for its downloads and errors. A panel that opens on a chat whose
 * browser is closed in the panel shows the chat's pages of the running
 * browser, such as the agent's pages from before a reload.
 */
export function useChatBrowserTabs({
  sessionId,
  open,
  available,
  state,
  dispatch,
  onInsideChange,
}: UseChatBrowserTabsOptions): ChatBrowserTabs {
  const tb = useTranslations("chat.browser");
  const browserInPanel = state.tabs.includes(RIGHT_PANEL_BROWSER_TAB);
  const browserSessionId = browserInPanel ? sessionId : null;
  const browserOpen = browserSessionId !== null;
  const onDownload = useCallback(
    ({ fileName }: BrowserDownload, downloadSessionId: string) => {
      // The page names the file, so bidi controls must not disguise it
      const shownName = stripBidiControls(fileName);
      toast.info(tb("download.saved", { fileName: shownName }), {
        action: {
          icon: SvgDownload,
          label: tb("download.action"),
          // An attachment link starts the download without leaving the page
          onClick: () =>
            downloadFile(shownName, {
              url: browserDownloadUrl(downloadSessionId, fileName),
            }),
        },
      });
    },
    [tb]
  );
  const stream = useBrowserStream({
    sessionId: browserSessionId,
    active: open,
    onDownload,
    onError: (message) => toast.error(tb("error"), { description: message }),
  });
  const pages = stream.state.tabs;
  const browserLive = stream.state.connection === "live";
  // The browser selects the page that it shows: its tab is the active one
  // while the browser shows. Until the stream lists the pages, one tab
  // stands for the browser.
  const selectedPage = pages.find(
    (page) => page.id === stream.state.selectedTabId
  );
  const tabId =
    selectedPage === undefined
      ? RIGHT_PANEL_BROWSER_TAB
      : browserPageTab(selectedPage.id);
  const tabs: ChatBrowserTab[] = [
    ...pages.map(
      (page): ChatBrowserTab => ({
        id: browserPageTab(page.id),
        title: browserPageTitle(page),
        agent: page.controller === "agent",
      })
    ),
    ...(browserOpen && selectedPage === undefined
      ? [{ id: RIGHT_PANEL_BROWSER_TAB, title: null, agent: false }]
      : []),
  ];

  const { send } = stream;
  const pageOfTab = (id: string) =>
    pages.find((page) => browserPageTab(page.id) === id);
  const selectTab = (id: string) => {
    const page = pageOfTab(id);
    if (page === undefined) return false;
    if (page.id !== selectedPage?.id) send({ type: "selectTab", tab: page.id });
    dispatch({ type: "showTab", tabId: RIGHT_PANEL_BROWSER_TAB });
    return true;
  };
  // "Open browser" before the stream is live opens its page once it is. A
  // live browser whose last page closes closes in the panel.
  // The pages asked for, and the chat whose browser gets them; closing the
  // browser drops them
  const newTabPendingRef = useRef<{ sessionId: string; count: number } | null>(
    null
  );
  const hadPagesRef = useRef(false);
  const pageCount = pages.length;
  const insideChange = useEffectEvent(onInsideChange);
  useEffect(() => {
    if (!browserLive) {
      hadPagesRef.current = false;
      return;
    }
    const pending = newTabPendingRef.current;
    newTabPendingRef.current = null;
    if (pending !== null && pending.sessionId === browserSessionId) {
      // A socket that closed since the render keeps the rest for the next
      // live render
      let count = pending.count;
      while (count > 0 && send({ type: "newTab" })) count--;
      if (count > 0) newTabPendingRef.current = { ...pending, count };
    }
    const hadPages = hadPagesRef.current;
    hadPagesRef.current = pageCount > 0;
    if (hadPages && pageCount === 0) {
      insideChange();
      dispatch({ type: "closeTab", tabId: RIGHT_PANEL_BROWSER_TAB });
    }
  }, [browserLive, browserSessionId, pageCount, send, dispatch]);
  // The panel's tab changes, and whether the browser is open, for the check
  // below. Declared before it, so that the check sees this render's values.
  const panelTabRef = useRef({
    activeId: state.activeId,
    changes: 0,
    browserOpen: browserInPanel,
  });
  useEffect(() => {
    const tab = panelTabRef.current;
    if (tab.activeId !== state.activeId) tab.changes += 1;
    tab.activeId = state.activeId;
    tab.browserOpen = browserInPanel;
  }, [state.activeId, browserInPanel]);
  const resume = useEffectEvent((show: boolean) => {
    if (show) insideChange();
    dispatch({ type: "resumeBrowser", show });
  });
  // The panel's last open state and chat, so that the check below tells an
  // opening by the user from a panel that was already open, such as one
  // restored by a reload or a chat that the user comes back to
  const lastOpenRef = useRef({ open, sessionId });
  // Once per opening of the panel on a chat whose browser is closed in the
  // panel. The browser shows when the user opened the panel and did not
  // change the tab meanwhile; else it joins in the background.
  useEffect(() => {
    const last = lastOpenRef.current;
    lastOpenRef.current = { open, sessionId };
    if (!open || !available || sessionId === null) return;
    if (panelTabRef.current.browserOpen) return;
    const opened = !last.open && last.sessionId === sessionId;
    const changesAtStart = panelTabRef.current.changes;
    const controller = new AbortController();
    void countRunningBrowserPages(
      () => browserViewUrl(sessionId, true),
      controller.signal
    ).then((pageCount) => {
      if (pageCount > 0 && !controller.signal.aborted)
        resume(opened && panelTabRef.current.changes === changesAtStart);
    });
    return () => controller.abort();
  }, [open, available, sessionId]);

  const openPage = () => {
    if (sessionId !== null && !(browserLive && send({ type: "newTab" }))) {
      const pending = newTabPendingRef.current;
      newTabPendingRef.current = {
        sessionId,
        count: pending?.sessionId === sessionId ? pending.count + 1 : 1,
      };
    }
    dispatch({ type: "openBrowser" });
  };
  const closeTab = (id: string) => {
    // The browser closes the page; its tab goes when the page list drops it.
    // Without a connection, the panel closes the browser and its pages.
    const page = pageOfTab(id);
    if (page === undefined && id !== RIGHT_PANEL_BROWSER_TAB) return false;
    if (page !== undefined && send({ type: "closeTab", tab: page.id }))
      return true;
    newTabPendingRef.current = null;
    dispatch({ type: "closeTab", tabId: RIGHT_PANEL_BROWSER_TAB });
    return true;
  };

  return {
    stream,
    sessionId: browserSessionId,
    shown: browserOpen && state.activeId === RIGHT_PANEL_BROWSER_TAB,
    tabId,
    tabs,
    selectTab,
    closeTab,
    openPage,
  };
}

const CHROME_POLL_MS = 2_000;

/**
 * The chat's use of the user's own Chrome; no fetch for a null chat. It polls
 * while `polling` or while the chat has access, as access changes in Chrome.
 */
export function useChromeBrowserState(
  sessionId: string | null,
  polling: boolean
): SWRResponse<ChromeBrowserState, FetchError> {
  // Stable across renders: SWR restarts its timer when this changes, and a
  // streaming reply renders often. A switch that waits for a Chrome to
  // connect polls too.
  const refreshInterval = useCallback(
    (data: ChromeBrowserState | undefined) =>
      polling ||
      data?.grant ||
      (data?.use_chrome && data.installations.length === 0)
        ? CHROME_POLL_MS
        : 0,
    [polling]
  );
  return useSWR<ChromeBrowserState, FetchError>(
    sessionId === null ? null : SWR_KEYS.chatChromeBrowser(sessionId),
    errorHandlingFetcher,
    { refreshInterval, errorRetryInterval: CHROME_POLL_MS }
  );
}

const installationsInterval = (data: unknown[] | undefined) =>
  data?.length === 0 ? CHROME_POLL_MS : 0;

/** The user's Chrome installations that are connected now. Polls while there
 * is none, so the switch turns on as soon as the extension connects. */
export function useChromeInstallations(
  enabled: boolean
): SWRResponse<unknown[], FetchError> {
  return useSWR<unknown[], FetchError>(
    enabled ? SWR_KEYS.chromeInstallations : null,
    errorHandlingFetcher,
    {
      refreshInterval: installationsInterval,
      errorRetryInterval: CHROME_POLL_MS,
    }
  );
}

/**
 * Drops the new chat's "Your Chrome" choice when an existing chat opens, so a
 * later new chat starts from the default browser again. The first message
 * takes the choice before its chat opens.
 */
export function useDropNewChatChromeOnOpen(): void {
  const sessionId = useChatSessionStore((state) => state.currentSessionId);
  useEffect(() => {
    if (sessionId !== null) useNewChatChrome.setState({ on: undefined });
  }, [sessionId]);
}

/** What the activity menu's Chrome row does, for its buttons and its keys. */
export interface ChromeActivityActions {
  /** Brings the agent's tab to the front in Chrome. */
  show: () => void;
  /** Ends the chat's use of Chrome. */
  stop: () => void;
  /** Saves the chat's "Your Chrome" switch off. */
  turnOff: () => void;
  /** A stop or a turn-off is in flight. */
  busy: boolean;
}

/**
 * The actions of the chat's Chrome row. `onChange` reads the chat's Chrome
 * state again after access ends.
 */
export function useChromeActivityActions(
  sessionId: string,
  onChange: () => Promise<void>
): ChromeActivityActions {
  const t = useTranslations("chat.activity.chrome");
  const [busy, setBusy] = useState(false);

  async function show() {
    try {
      await showChromeTab(sessionId);
    } catch {
      toast.error(t("showError"));
    }
  }

  async function end(request: () => Promise<void>, error: string) {
    if (busy) return;
    setBusy(true);
    try {
      await request();
      await onChange();
    } catch {
      toast.error(error);
    } finally {
      setBusy(false);
    }
  }

  return {
    show: () => void show(),
    stop: () =>
      void end(async () => {
        await stopChromeShare(sessionId);
      }, t("stopError")),
    turnOff: () =>
      void end(async () => {
        await setChromeSwitch(sessionId, false);
      }, t("missing.error")),
    busy,
  };
}
