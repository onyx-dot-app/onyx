import { create } from "zustand";
import {
  ChatState,
  RegenerationState,
  Message,
  ChatSessionSharedStatus,
  BackendChatSession,
  ChatStream,
  FeedbackType,
} from "@/app/app/types";
import {
  getLatestMessageChain,
  getLatestTurn,
  getMessageByMessageId,
  MessageTreeState,
} from "../services/messageTree";
import { useMemo } from "react";
import {
  readPanelPreferences,
  savePanelPreferences,
} from "@/lib/outputPanel/preferences";
import {
  CHAT_PANEL_STORAGE_PREFIX,
  INITIAL_RIGHT_PANEL,
  RIGHT_PANEL_BROWSER_TAB,
  RIGHT_PANEL_FILES_TAB,
  RIGHT_PANEL_SOURCES_TAB,
  rightPanelFileTab,
  rightPanelReducer,
  showsSources,
  type ChatPanelTab,
  type ChatRightPanelAction,
  type ChatRightPanelState,
} from "@/lib/chat/rightPanel";
import type { ChatToolOptions } from "@/lib/tools/types";
import {
  addLoadedPublishedFiles,
  type ChatLoad,
  NO_LOADED_PUBLISHED_FILES,
  type LoadedPublishedFiles,
} from "@/lib/chat/publishedFiles";

/** An error that belongs to the session, not to a saved message. */
export interface SessionError {
  error: string;
  affectsRunStatus?: false;
  errorCode?: string;
  isRetryable?: boolean;
  details?: Record<string, any>;
  stackTrace?: string | null;
}

interface ChatSessionData {
  sessionId: string;
  runMarkerSuppressed?: boolean;
  messageTree: MessageTreeState;
  chatState: ChatState;
  regenerationState: RegenerationState | null;
  canContinue: boolean;
  submittedMessage: string;
  maxTokens: number;
  chatSessionSharedStatus: ChatSessionSharedStatus;
  selectedNodeIdForDocDisplay: number | null; // should be the node ID, not the message ID
  abortController: AbortController;
  sendAcknowledged?: Promise<ChatStream | null>;
  // Resolves after the reader applies its final packets, with any send rejection.
  readerFinished?: Promise<SessionError | void>;
  hasPerformedInitialScroll: boolean;
  // The chat's right panel (lib/chat/rightPanel.ts). It stays while the
  // panel is closed, so reopening it, or coming back to the chat, restores
  // its tabs, size, search and seen files.
  rightPanel: ChatRightPanelState;
  hasSentLocalUserMessage: boolean;

  // Session-specific state (previously global)
  isFetchingChatMessages: boolean;
  // Paged loading: the current branch has messages above the loaded ones.
  hasOlderMessages: boolean;
  // An older page failed to load, so `hasOlderMessages` was turned off to
  // stop retrying; reopening the chat tries again.
  olderMessagesFailed: boolean;
  // What the chat's loads gave of its published files
  // (lib/chat/publishedFiles.ts)
  loadedPublishedFiles: LoadedPublishedFiles;
  // The `approvals_version` of the load whose approval requests the chat shows.
  approvalsVersion?: string;
  isLoadingOlderMessages: boolean;
  uncaughtError: SessionError | null;
  loadingError: string | null;
  isReady: boolean;

  // Session metadata
  lastAccessed: Date;
  isLoaded: boolean;
  description?: string;
  personaId?: number;
  // Pinned at creation server-side, so it outlives the live UI toggle.
  incognito?: boolean;
  // The chat's saved tools and search filters, owned by the server; the tab's
  // only copy for a chat that stores no content. Undefined until known.
  toolOptions?: ChatToolOptions | null;
  // The user's changes to those options that the server has not confirmed;
  // the composer shows them over the server's copy.
  toolOptionsEdits?: Partial<ChatToolOptions>;
  // Counts the server's confirmations of those options; a chat load that
  // started before the latest one carries an older copy.
  toolOptionsVersion?: number;

  // Streaming duration tracking
  streamingStartTime?: number;

  // True while the smooth-streaming typewriter is running its post-finish
  // adaptive drain. Auto-scroll pauses during this window so the page
  // doesn't yank as the typewriter speeds up — the user is reading at
  // this point, not watching new content arrive.
  isStreamDraining: boolean;
}

interface ChatSessionStore {
  // Session management
  currentSessionId: string | null;
  sessions: Map<string, ChatSessionData>;

  // Actions - Session Management
  setCurrentSession: (sessionId: string | null) => void;
  suppressRunMarkers: (sessionId?: string) => void;
  createSession: (
    sessionId: string,
    initialData?: Partial<ChatSessionData>
  ) => void;
  updateSessionData: (
    sessionId: string,
    updates: Partial<ChatSessionData>
  ) => void;
  /**
   * Applies the page of `chatLoad`, a load of the chat from the server
   * (`startChatLoad`): the load's approvals version and published files, with
   * `updates` for the rest.
   */
  applyLoadedSession: (
    sessionId: string,
    loaded: BackendChatSession,
    chatLoad: ChatLoad,
    updates: Partial<ChatSessionData>
  ) => void;
  updateSessionMessageTree: (
    sessionId: string,
    messageTree: MessageTreeState
  ) => void;
  updateSessionAndMessageTree: (
    sessionId: string,
    messageTree: MessageTreeState
  ) => void;

  // Actions - Message Management
  updateChatState: (sessionId: string, chatState: ChatState) => void;
  updateRegenerationState: (
    sessionId: string,
    state: RegenerationState | null
  ) => void;
  updateCanContinue: (sessionId: string, canContinue: boolean) => void;
  updateSubmittedMessage: (sessionId: string, message: string) => void;
  updateMessageFeedback: (
    sessionId: string,
    messageId: number,
    feedback: string | null
  ) => void;
  updateCurrentMessageFeedback: (
    messageId: number,
    feedback: string | null
  ) => void;
  updateSelectedNodeForDocDisplay: (
    sessionId: string,
    selectedMessageForDocDisplay: number | null
  ) => void;
  updateHasPerformedInitialScroll: (
    sessionId: string,
    hasPerformedInitialScroll: boolean
  ) => void;
  /** Applies a right panel transition to the open chat. */
  updateCurrentRightPanel: (action: ChatRightPanelAction) => void;
  updateHasSentLocalUserMessage: (
    sessionId: string,
    hasSentLocalUserMessage: boolean
  ) => void;
  updateCurrentHasSentLocalUserMessage: (
    hasSentLocalUserMessage: boolean
  ) => void;

  // Convenience functions that automatically use current session ID
  updateCurrentSelectedNodeForDocDisplay: (
    selectedNodeForDocDisplay: number | null
  ) => void;
  updateCurrentChatSessionSharedStatus: (
    chatSessionSharedStatus: ChatSessionSharedStatus
  ) => void;
  updateCurrentChatState: (chatState: ChatState) => void;
  updateCurrentRegenerationState: (
    regenerationState: RegenerationState | null
  ) => void;
  updateCurrentCanContinue: (canContinue: boolean) => void;
  updateCurrentSubmittedMessage: (submittedMessage: string) => void;

  // Actions - Session-specific State (previously global)
  setIsFetchingChatMessages: (sessionId: string, fetching: boolean) => void;
  setUncaughtError: (sessionId: string, error: SessionError | null) => void;
  setLoadingError: (sessionId: string, error: string | null) => void;
  setIsReady: (sessionId: string, ready: boolean) => void;

  // Actions - Streaming Duration
  setStreamingStartTime: (sessionId: string, time: number | null) => void;
  getStreamingStartTime: (sessionId: string) => number | undefined;

  setIsStreamDraining: (sessionId: string, draining: boolean) => void;

  // Actions - Abort Controllers
  setAbortController: (sessionId: string, controller: AbortController) => void;
  abortSession: (sessionId: string) => void;
  abortAllSessions: () => void;

  // Utilities
  initializeSession: (
    sessionId: string,
    backendSession?: BackendChatSession,
    toolOptionsVersion?: number
  ) => void;
  cleanupOldSessions: (maxSessions?: number) => void;
}

const createInitialSessionData = (
  sessionId: string,
  initialData?: Partial<ChatSessionData>
): ChatSessionData => ({
  sessionId,
  messageTree: new Map<number, Message>(),
  chatState: "input",
  regenerationState: null,
  canContinue: false,
  submittedMessage: "",
  maxTokens: 128_000,
  chatSessionSharedStatus: ChatSessionSharedStatus.Private,
  selectedNodeIdForDocDisplay: null,
  abortController: new AbortController(),
  hasPerformedInitialScroll: true,
  rightPanel: {
    ...INITIAL_RIGHT_PANEL,
    // The chat's panel from session storage: its width, mode and tabs. The
    // browser's pages come from its stream, so the browser is not stored.
    // Malformed values are dropped.
    ...readPanelPreferences(
      `${CHAT_PANEL_STORAGE_PREFIX}${sessionId}`,
      // oxlint-disable-next-line anti-slop/no-unknown-parameters -- Parses untrusted browser storage at the I/O boundary.
      (stored: unknown): Partial<ChatRightPanelState> | undefined => {
        if (typeof stored !== "object" || stored === null) return undefined;
        const proportion =
          "proportion" in stored &&
          typeof stored.proportion === "number" &&
          stored.proportion > 0 &&
          stored.proportion < 1
            ? stored.proportion
            : INITIAL_RIGHT_PANEL.proportion;
        const stringOrNull = (value: unknown): value is string | null =>
          value === null || typeof value === "string";
        const tabs = (
          "tabs" in stored && Array.isArray(stored.tabs) ? stored.tabs : []
        )
          // oxlint-disable-next-line anti-slop/no-unknown-parameters -- Parses untrusted browser storage at the I/O boundary.
          .flatMap((tab: unknown): ChatPanelTab[] => {
            if (
              tab === RIGHT_PANEL_FILES_TAB ||
              tab === RIGHT_PANEL_SOURCES_TAB
            )
              return [tab];
            if (
              typeof tab !== "object" ||
              tab === null ||
              !("pinned" in tab) ||
              typeof tab.pinned !== "boolean" ||
              !("file" in tab) ||
              typeof tab.file !== "object" ||
              tab.file === null
            )
              return [];
            const { pinned, file } = tab;
            return "file_id" in file &&
              typeof file.file_id === "string" &&
              "name" in file &&
              typeof file.name === "string" &&
              "title" in file &&
              stringOrNull(file.title) &&
              "path" in file &&
              typeof file.path === "string" &&
              "display_path" in file &&
              typeof file.display_path === "string" &&
              "size" in file &&
              typeof file.size === "number" &&
              "mime_type" in file &&
              typeof file.mime_type === "string" &&
              "artifact_id" in file &&
              stringOrNull(file.artifact_id) &&
              "version" in file &&
              (file.version === null || typeof file.version === "number") &&
              "thumbnail_file_id" in file &&
              stringOrNull(file.thumbnail_file_id) &&
              (!("chat_id" in file) || stringOrNull(file.chat_id))
              ? [
                  {
                    pinned,
                    file: {
                      file_id: file.file_id,
                      name: file.name,
                      title: file.title,
                      path: file.path,
                      display_path: file.display_path,
                      size: file.size,
                      mime_type: file.mime_type,
                      artifact_id: file.artifact_id,
                      version: file.version,
                      thumbnail_file_id: file.thumbnail_file_id,
                      chat_id:
                        "chat_id" in file && stringOrNull(file.chat_id)
                          ? file.chat_id
                          : null,
                    },
                  },
                ]
              : [];
          });
        const tabIds = tabs.map((tab) =>
          typeof tab === "string" ? tab : rightPanelFileTab(tab.file)
        );
        // The history holds only open Files tabs
        const history = (
          "history" in stored && Array.isArray(stored.history)
            ? stored.history
            : []
        ).filter(
          (id: unknown): id is string =>
            typeof id === "string" &&
            id !== RIGHT_PANEL_SOURCES_TAB &&
            tabIds.includes(id)
        );
        // A stored active tab that is not restored, such as the browser,
        // gives way to the last shown Files tab, else the first tab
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
    ),
  },
  hasSentLocalUserMessage: false,

  // Session-specific state defaults
  isFetchingChatMessages: false,
  hasOlderMessages: false,
  olderMessagesFailed: false,
  loadedPublishedFiles: NO_LOADED_PUBLISHED_FILES,
  isLoadingOlderMessages: false,
  uncaughtError: null,
  loadingError: null,
  isReady: true,

  lastAccessed: new Date(),
  isLoaded: false,
  isStreamDraining: false,
  ...initialData,
});

// Chats kept in memory per tab. Older idle ones are dropped; opening one
// again fetches it from the server.
const MAX_CACHED_SESSIONS = 10;

export const useChatSessionStore = create<ChatSessionStore>()((set, get) => ({
  // Initial state
  currentSessionId: null,
  sessions: new Map<string, ChatSessionData>(),

  // Session Management Actions
  setCurrentSession: (sessionId: string | null) => {
    set((state) => {
      if (sessionId && !state.sessions.has(sessionId)) {
        // Create new session if it doesn't exist
        const newSession = createInitialSessionData(sessionId);
        const newSessions = new Map(state.sessions);
        newSessions.set(sessionId, newSession);

        return {
          currentSessionId: sessionId,
          sessions: newSessions,
        };
      }

      // Update last accessed for the new current session
      if (sessionId && state.sessions.has(sessionId)) {
        const session = state.sessions.get(sessionId)!;
        const updatedSession = { ...session, lastAccessed: new Date() };
        const newSessions = new Map(state.sessions);
        newSessions.set(sessionId, updatedSession);

        return {
          currentSessionId: sessionId,
          sessions: newSessions,
        };
      }

      return { currentSessionId: sessionId };
    });
    // A long-lived tab would otherwise keep every chat it ever opened.
    get().cleanupOldSessions();
  },

  suppressRunMarkers: (sessionId) => {
    set((state) => {
      const sessions = new Map(state.sessions);
      for (const [id, session] of sessions) {
        if (!sessionId || sessionId === id) {
          sessions.set(id, { ...session, runMarkerSuppressed: true });
        }
      }
      return { sessions };
    });
  },

  createSession: (
    sessionId: string,
    initialData?: Partial<ChatSessionData>
  ) => {
    set((state) => {
      const newSession = createInitialSessionData(sessionId, initialData);
      const newSessions = new Map(state.sessions);
      newSessions.set(sessionId, newSession);

      return { sessions: newSessions };
    });
  },

  applyLoadedSession: (
    sessionId: string,
    loaded: BackendChatSession,
    chatLoad: ChatLoad,
    updates: Partial<ChatSessionData>
  ) => {
    get().updateSessionData(sessionId, {
      approvalsVersion: loaded.approvals_version,
      loadedPublishedFiles: addLoadedPublishedFiles(
        get().sessions.get(sessionId)?.loadedPublishedFiles ??
          NO_LOADED_PUBLISHED_FILES,
        loaded,
        chatLoad
      ),
      ...updates,
    });
  },

  updateSessionData: (sessionId: string, updates: Partial<ChatSessionData>) => {
    set((state) => {
      const session = state.sessions.get(sessionId);
      const updatedSession = {
        ...(session || createInitialSessionData(sessionId)),
        ...updates,
        lastAccessed: new Date(),
      };
      const newSessions = new Map(state.sessions);
      newSessions.set(sessionId, updatedSession);

      return { sessions: newSessions };
    });
  },

  updateSessionMessageTree: (
    sessionId: string,
    messageTree: MessageTreeState
  ) => {
    get().updateSessionData(sessionId, { messageTree });
  },

  updateSessionAndMessageTree: (
    sessionId: string,
    messageTree: MessageTreeState
  ) => {
    set((state) => {
      // Ensure session exists
      const existingSession = state.sessions.get(sessionId);
      const session = existingSession || createInitialSessionData(sessionId);

      // Update session with new message tree
      const updatedSession = {
        ...session,
        messageTree,
        lastAccessed: new Date(),
      };

      const newSessions = new Map(state.sessions);
      newSessions.set(sessionId, updatedSession);

      // Return both updates in a single state change
      return {
        currentSessionId: sessionId,
        sessions: newSessions,
      };
    });
  },

  // Message Management Actions
  updateChatState: (sessionId: string, chatState: ChatState) => {
    get().updateSessionData(sessionId, { chatState });
  },

  updateRegenerationState: (
    sessionId: string,
    regenerationState: RegenerationState | null
  ) => {
    get().updateSessionData(sessionId, { regenerationState });
  },

  updateCanContinue: (sessionId: string, canContinue: boolean) => {
    get().updateSessionData(sessionId, { canContinue });
  },

  updateSubmittedMessage: (sessionId: string, submittedMessage: string) => {
    get().updateSessionData(sessionId, { submittedMessage });
  },

  updateMessageFeedback: (
    sessionId: string,
    messageId: number,
    feedback: string | null
  ) => {
    set((state) => {
      const session = state.sessions.get(sessionId);
      if (!session) {
        console.warn(`Session ${sessionId} not found`);
        return state;
      }

      const message = getMessageByMessageId(session.messageTree, messageId);
      if (!message) {
        console.warn(`Message ${messageId} not found in session ${sessionId}`);
        return state;
      }

      // Create new message object with updated feedback (immutable update)
      const updatedMessage = {
        ...message,
        currentFeedback: feedback as FeedbackType | null,
      };

      // Create new messageTree Map with updated message
      const newMessageTree = new Map(session.messageTree);
      newMessageTree.set(message.nodeId, updatedMessage);

      // Create new session object with new messageTree
      const updatedSession = {
        ...session,
        messageTree: newMessageTree,
        lastAccessed: new Date(),
      };

      const newSessions = new Map(state.sessions);
      newSessions.set(sessionId, updatedSession);

      return { sessions: newSessions };
    });
  },

  updateCurrentMessageFeedback: (
    messageId: number,
    feedback: string | null
  ) => {
    const { currentSessionId } = get();
    if (currentSessionId) {
      get().updateMessageFeedback(currentSessionId, messageId, feedback);
    }
  },

  updateSelectedNodeForDocDisplay: (
    sessionId: string,
    selectedMessageForDocDisplay: number | null
  ) => {
    get().updateSessionData(sessionId, {
      selectedNodeIdForDocDisplay: selectedMessageForDocDisplay,
    });
  },

  updateHasPerformedInitialScroll: (
    sessionId: string,
    hasPerformedInitialScroll: boolean
  ) => {
    get().updateSessionData(sessionId, { hasPerformedInitialScroll });
  },

  updateCurrentRightPanel: (action: ChatRightPanelAction) => {
    const { currentSessionId, sessions } = get();
    const session = currentSessionId ? sessions.get(currentSessionId) : null;
    if (!currentSessionId || !session) return;
    const rightPanel = rightPanelReducer(session.rightPanel, action);
    if (rightPanel === session.rightPanel) return;
    get().updateSessionData(currentSessionId, { rightPanel });
    const previous = session.rightPanel;
    if (
      rightPanel.proportion !== previous.proportion ||
      rightPanel.mode !== previous.mode ||
      rightPanel.tabs !== previous.tabs ||
      rightPanel.activeId !== previous.activeId ||
      rightPanel.history !== previous.history
    )
      savePanelPreferences(`${CHAT_PANEL_STORAGE_PREFIX}${currentSessionId}`, {
        proportion: rightPanel.proportion,
        mode: rightPanel.mode,
        tabs: rightPanel.tabs.filter((tab) => tab !== RIGHT_PANEL_BROWSER_TAB),
        activeId: rightPanel.activeId,
        history: rightPanel.history,
      });
  },

  updateHasSentLocalUserMessage: (
    sessionId: string,
    hasSentLocalUserMessage: boolean
  ) => {
    get().updateSessionData(sessionId, { hasSentLocalUserMessage });
  },

  updateCurrentHasSentLocalUserMessage: (hasSentLocalUserMessage: boolean) => {
    const { currentSessionId } = get();
    if (currentSessionId) {
      get().updateHasSentLocalUserMessage(
        currentSessionId,
        hasSentLocalUserMessage
      );
    }
  },

  // Convenience functions that automatically use current session ID
  updateCurrentSelectedNodeForDocDisplay: (
    selectedNodeForDocDisplay: number | null
  ) => {
    const { currentSessionId } = get();
    if (currentSessionId) {
      get().updateSelectedNodeForDocDisplay(
        currentSessionId,
        selectedNodeForDocDisplay
      );
    }
  },

  updateCurrentChatSessionSharedStatus: (
    chatSessionSharedStatus: ChatSessionSharedStatus
  ) => {
    const { currentSessionId } = get();
    if (currentSessionId) {
      get().updateSessionData(currentSessionId, { chatSessionSharedStatus });
    }
  },

  updateCurrentChatState: (chatState: ChatState) => {
    const { currentSessionId } = get();
    if (currentSessionId) {
      get().updateChatState(currentSessionId, chatState);
    }
  },

  updateCurrentRegenerationState: (
    regenerationState: RegenerationState | null
  ) => {
    const { currentSessionId } = get();
    if (currentSessionId) {
      get().updateRegenerationState(currentSessionId, regenerationState);
    }
  },

  updateCurrentCanContinue: (canContinue: boolean) => {
    const { currentSessionId } = get();
    if (currentSessionId) {
      get().updateCanContinue(currentSessionId, canContinue);
    }
  },

  updateCurrentSubmittedMessage: (submittedMessage: string) => {
    const { currentSessionId } = get();
    if (currentSessionId) {
      get().updateSubmittedMessage(currentSessionId, submittedMessage);
    }
  },

  // Session-specific State Actions (previously global)
  setIsFetchingChatMessages: (
    sessionId: string,
    isFetchingChatMessages: boolean
  ) => {
    get().updateSessionData(sessionId, { isFetchingChatMessages });
  },

  setUncaughtError: (sessionId: string, uncaughtError: SessionError | null) => {
    get().updateSessionData(sessionId, { uncaughtError });
  },

  setLoadingError: (sessionId: string, loadingError: string | null) => {
    get().updateSessionData(sessionId, { loadingError });
  },

  setIsReady: (sessionId: string, isReady: boolean) => {
    get().updateSessionData(sessionId, { isReady });
  },

  // Streaming Duration Actions
  setStreamingStartTime: (sessionId: string, time: number | null) => {
    get().updateSessionData(sessionId, {
      streamingStartTime: time ?? undefined,
    });
  },

  getStreamingStartTime: (sessionId: string) => {
    return get().sessions.get(sessionId)?.streamingStartTime;
  },

  setIsStreamDraining: (sessionId: string, draining: boolean) => {
    const session = get().sessions.get(sessionId);
    if (!session || session.isStreamDraining === draining) return;
    get().updateSessionData(sessionId, { isStreamDraining: draining });
  },

  // Abort Controller Actions
  setAbortController: (sessionId: string, controller: AbortController) => {
    get().updateSessionData(sessionId, {
      abortController: controller,
      sendAcknowledged: undefined,
      readerFinished: undefined,
    });
  },

  abortSession: (sessionId: string) => {
    const session = get().sessions.get(sessionId);
    if (session?.abortController) {
      session.abortController.abort();
      get().updateSessionData(sessionId, {
        abortController: new AbortController(),
      });
    }
  },

  abortAllSessions: () => {
    const { sessions } = get();
    sessions.forEach((session, sessionId) => {
      if (session.abortController) {
        session.abortController.abort();
        get().updateSessionData(sessionId, {
          abortController: new AbortController(),
        });
      }
    });
  },

  // Utilities
  initializeSession: (
    sessionId: string,
    backendSession?: BackendChatSession,
    toolOptionsVersion: number = 0
  ) => {
    const existingSession = get().sessions.get(sessionId);
    // A load that started before a save was confirmed holds stale options.
    // The server never clears stored options, so a load without them keeps
    // the tab's copy: that chat stores none, and the tab holds the only copy.
    const optionsAreCurrent =
      (existingSession?.toolOptionsVersion ?? 0) === toolOptionsVersion &&
      (backendSession?.tool_options != null ||
        existingSession?.toolOptions == null);
    const initialData: Partial<ChatSessionData> = {
      isLoaded: true,
      description: backendSession?.description,
      personaId: backendSession?.persona_id,
      incognito: backendSession?.incognito ?? false,
      ...(backendSession &&
        optionsAreCurrent && {
          toolOptions: backendSession.tool_options ?? null,
        }),
    };

    if (existingSession) {
      get().updateSessionData(sessionId, initialData);
    } else {
      get().createSession(sessionId, initialData);
    }
  },

  cleanupOldSessions: (maxSessions: number = MAX_CACHED_SESSIONS) => {
    set((state) => {
      if (state.sessions.size <= maxSessions) {
        return state;
      }

      // Only idle sessions are evicted: the open one, one that is streaming or
      // otherwise busy, and one that may be
      // incognito stay. An incognito chat cannot be rebuilt from the server,
      // so this tab holds its only copy; a session whose incognito state is
      // not known yet (a send can run before its load sets the flag) counts as
      // incognito, unless it holds no messages: a chat left before it loaded
      // is an empty placeholder with nothing to lose. A session still
      // fetching can go: its fetch no longer owns the session and discards
      // the result.
      const isEvictable = (sessionId: string, session: ChatSessionData) =>
        sessionId !== state.currentSessionId &&
        session.chatState === "input" &&
        (session.incognito === false ||
          (session.incognito === undefined && session.messageTree.size === 0));

      const evictable = Array.from(state.sessions.entries())
        .filter(([sessionId, session]) => isEvictable(sessionId, session))
        .sort(
          ([, a], [, b]) => b.lastAccessed.getTime() - a.lastAccessed.getTime()
        );
      const keptBusy = state.sessions.size - evictable.length;
      // The most recently used idle sessions fill the room the busy ones leave.
      const toRemove = evictable.slice(Math.max(maxSessions - keptBusy, 0));
      if (toRemove.length === 0) {
        return state;
      }

      const newSessions = new Map(state.sessions);
      toRemove.forEach(([sessionId]) => newSessions.delete(sessionId));
      return { sessions: newSessions };
    });
  },
}));

export const useCurrentMessageTree = () =>
  useChatSessionStore((state) => {
    const { currentSessionId, sessions } = state;
    const currentSession = currentSessionId
      ? sessions.get(currentSessionId)
      : null;
    return currentSession?.messageTree;
  });

export const useCurrentMessageHistory = () => {
  const messageTree = useCurrentMessageTree();
  return useMemo(() => {
    if (!messageTree) {
      return [];
    }
    return getLatestMessageChain(messageTree);
  }, [messageTree]);
};

export const useCurrentChatState = () =>
  useChatSessionStore((state) => {
    const { currentSessionId, sessions } = state;
    const currentSession = currentSessionId
      ? sessions.get(currentSessionId)
      : null;
    return currentSession?.chatState || "input";
  });

/**
 * The reader has the server's stop packet for every response of the open
 * chat's latest turn. Only rendering and settlement remain, so the turn cannot
 * be stopped.
 */
export const useCurrentResponseStopped = () =>
  useChatSessionStore((state) => {
    const { currentSessionId, sessions } = state;
    const currentSession = currentSessionId
      ? sessions.get(currentSessionId)
      : null;
    if (!currentSession) return false;
    // Each model of a multi-model turn is a sibling that ends with its own stop.
    const turn = getLatestTurn(currentSession.messageTree);
    return (
      turn.length > 0 &&
      turn.every((node) => node.packets.at(-1)?.obj.type === "stop")
    );
  });

export const useUncaughtError = () =>
  useChatSessionStore((state) => {
    const { currentSessionId, sessions } = state;
    const currentSession = currentSessionId
      ? sessions.get(currentSessionId)
      : null;
    return currentSession?.uncaughtError || null;
  });

export const useLoadingError = () =>
  useChatSessionStore((state) => {
    const { currentSessionId, sessions } = state;
    const currentSession = currentSessionId
      ? sessions.get(currentSessionId)
      : null;
    return currentSession?.loadingError || null;
  });

export const useIsReady = () =>
  useChatSessionStore((state) => {
    const { currentSessionId, sessions } = state;
    const currentSession = currentSessionId
      ? sessions.get(currentSessionId)
      : null;
    return currentSession?.isReady ?? true;
  });

/** The open chat has older messages to load above the loaded ones. */
export const useHasOlderMessages = () =>
  useChatSessionStore((state) => {
    const { currentSessionId, sessions } = state;
    const currentSession = currentSessionId
      ? sessions.get(currentSessionId)
      : null;
    return currentSession?.hasOlderMessages ?? false;
  });

/** An older page of the open chat failed to load, so older messages are missing. */
export const useOlderMessagesFailed = () =>
  useChatSessionStore((state) => {
    const { currentSessionId, sessions } = state;
    const currentSession = currentSessionId
      ? sessions.get(currentSessionId)
      : null;
    return currentSession?.olderMessagesFailed ?? false;
  });

/** The open chat is loading a page of older messages. */
export const useIsLoadingOlderMessages = () =>
  useChatSessionStore((state) => {
    const { currentSessionId, sessions } = state;
    const currentSession = currentSessionId
      ? sessions.get(currentSessionId)
      : null;
    return currentSession?.isLoadingOlderMessages ?? false;
  });

export const useIsFetchingChatMessages = () =>
  useChatSessionStore((state) => {
    const { currentSessionId, sessions } = state;
    const currentSession = currentSessionId
      ? sessions.get(currentSessionId)
      : null;
    return currentSession?.isFetchingChatMessages ?? false;
  });

/** The open chat's right panel (lib/chat/rightPanel.ts). */
export const useCurrentRightPanelState = () =>
  useChatSessionStore((state) => {
    const { currentSessionId, sessions } = state;
    const currentSession = currentSessionId
      ? sessions.get(currentSessionId)
      : null;
    return currentSession?.rightPanel ?? INITIAL_RIGHT_PANEL;
  });

/** Whether the open chat's right panel shows Sources. */
export const useSourcesShown = () =>
  useChatSessionStore((state) => {
    const { currentSessionId, sessions } = state;
    const currentSession = currentSessionId
      ? sessions.get(currentSessionId)
      : null;
    return currentSession ? showsSources(currentSession.rightPanel) : false;
  });

/** Whether the open chat's right panel is open, on any tab. */
export const useRightPanelShown = () =>
  useChatSessionStore((state) => {
    const { currentSessionId, sessions } = state;
    const currentSession = currentSessionId
      ? sessions.get(currentSessionId)
      : null;
    return (
      (currentSession?.rightPanel ?? INITIAL_RIGHT_PANEL).mode !== "closed"
    );
  });

/** Closes the open chat's right panel, or opens it on Files. */
export function toggleRightPanelInChat(): void {
  const store = useChatSessionStore.getState();
  const { currentSessionId, sessions } = store;
  const session =
    currentSessionId !== null ? sessions.get(currentSessionId) : undefined;
  if (!session) return;
  store.updateCurrentRightPanel(
    session.rightPanel.mode !== "closed"
      ? { type: "closePanel" }
      : { type: "showFiles" }
  );
}

/** Opens the Browser tab when `sessionId` is the open chat. */
export function openBrowserInChat(sessionId: string | null): void {
  const store = useChatSessionStore.getState();
  if (sessionId === null || store.currentSessionId !== sessionId) return;
  store.updateCurrentRightPanel({ type: "openBrowser" });
}

/**
 * The agent the open session was created with, from the session the backend
 * actually returned. `useChatSessions` cannot answer this for every session:
 * it pages 50 at a time, so an older chat is missing from its list.
 */
export const useCurrentSessionPersonaId = () =>
  useChatSessionStore((state) => {
    const { currentSessionId, sessions } = state;
    const currentSession = currentSessionId
      ? sessions.get(currentSessionId)
      : null;
    return currentSession?.personaId ?? null;
  });

export const useSelectedNodeForDocDisplay = () =>
  useChatSessionStore((state) => {
    const { currentSessionId, sessions } = state;
    const currentSession = currentSessionId
      ? sessions.get(currentSessionId)
      : null;
    return currentSession?.selectedNodeIdForDocDisplay || null;
  });

export const useHasSentLocalUserMessage = () =>
  useChatSessionStore((state) => {
    const { currentSessionId, sessions } = state;
    const currentSession = currentSessionId
      ? sessions.get(currentSessionId)
      : null;
    return currentSession?.hasSentLocalUserMessage || false;
  });

export const useStreamingStartTime = () =>
  useChatSessionStore((state) => {
    const { currentSessionId, sessions } = state;
    const currentSession = currentSessionId
      ? sessions.get(currentSessionId)
      : null;
    return currentSession?.streamingStartTime;
  });

export const useCurrentIsStreamDraining = () =>
  useChatSessionStore((state) => {
    const { currentSessionId, sessions } = state;
    const currentSession = currentSessionId
      ? sessions.get(currentSessionId)
      : null;
    return currentSession?.isStreamDraining ?? false;
  });
