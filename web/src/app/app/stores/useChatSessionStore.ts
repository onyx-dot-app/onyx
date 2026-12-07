import { create } from "zustand";
import { useShallow } from "zustand/react/shallow";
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
  parseStoredRightPanel,
  RIGHT_PANEL_BROWSER_TAB,
  rightPanelReducer,
  showsSources,
  storedSourcesMessageSchema,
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
  selectedNodeIdForDocDisplay: number | null;
  abortController: AbortController;
  sendAcknowledged?: Promise<ChatStream | null>;
  readerFinished?: Promise<SessionError | void>;
  hasPerformedInitialScroll: boolean;
  rightPanel: ChatRightPanelState;
  hasSentLocalUserMessage: boolean;

  isFetchingChatMessages: boolean;
  hasOlderMessages: boolean;
  olderMessagesFailed: boolean;
  loadedPublishedFiles: LoadedPublishedFiles;
  approvalsVersion?: string;
  isLoadingOlderMessages: boolean;
  uncaughtError: SessionError | null;
  loadingError: string | null;
  isReady: boolean;

  lastAccessed: Date;
  isLoaded: boolean;
  description?: string;
  personaId?: number;
  incognito?: boolean;
  toolOptions?: ChatToolOptions | null;
  toolOptionsEdits?: Partial<ChatToolOptions>;
  toolOptionsVersion?: number;

  streamingStartTime?: number;

  isStreamDraining: boolean;
}

interface ChatSessionStore {
  currentSessionId: string | null;
  sessions: Map<string, ChatSessionData>;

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

  setIsFetchingChatMessages: (sessionId: string, fetching: boolean) => void;
  setUncaughtError: (sessionId: string, error: SessionError | null) => void;
  setLoadingError: (sessionId: string, error: string | null) => void;
  setIsReady: (sessionId: string, ready: boolean) => void;

  setStreamingStartTime: (sessionId: string, time: number | null) => void;
  getStreamingStartTime: (sessionId: string) => number | undefined;

  setIsStreamDraining: (sessionId: string, draining: boolean) => void;

  setAbortController: (sessionId: string, controller: AbortController) => void;
  abortSession: (sessionId: string) => void;
  abortAllSessions: () => void;

  initializeSession: (
    sessionId: string,
    backendSession?: BackendChatSession,
    toolOptionsVersion?: number
  ) => void;
  cleanupOldSessions: (maxSessions?: number) => void;
}

// The browser's pages come from its stream, so the browser is not stored
function saveRightPanel(
  sessionId: string,
  { rightPanel, selectedNodeIdForDocDisplay, messageTree }: ChatSessionData
): void {
  savePanelPreferences(`${CHAT_PANEL_STORAGE_PREFIX}${sessionId}`, {
    proportion: rightPanel.proportion,
    mode: rightPanel.mode,
    tabs: rightPanel.tabs.filter((tab) => tab !== RIGHT_PANEL_BROWSER_TAB),
    activeId: rightPanel.activeId,
    history: rightPanel.history,
    sourcesMessageId:
      selectedNodeIdForDocDisplay === null ||
      !messageTree.has(selectedNodeIdForDocDisplay)
        ? selectedNodeIdForDocDisplay
        : (messageTree.get(selectedNodeIdForDocDisplay)?.messageId ?? null),
  });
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
  selectedNodeIdForDocDisplay:
    readPanelPreferences(
      `${CHAT_PANEL_STORAGE_PREFIX}${sessionId}`,
      (stored) =>
        storedSourcesMessageSchema.isValidSync(stored, { strict: true })
          ? stored.sourcesMessageId
          : undefined
    ) ?? null,
  abortController: new AbortController(),
  hasPerformedInitialScroll: true,
  rightPanel: {
    ...INITIAL_RIGHT_PANEL,
    // The browser's pages come from its stream, so the browser is not stored
    ...readPanelPreferences(
      `${CHAT_PANEL_STORAGE_PREFIX}${sessionId}`,
      parseStoredRightPanel
    ),
  },
  hasSentLocalUserMessage: false,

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

const MAX_CACHED_SESSIONS = 10;

export const useChatSessionStore = create<ChatSessionStore>()((set, get) => ({
  currentSessionId: null,
  sessions: new Map<string, ChatSessionData>(),

  setCurrentSession: (sessionId: string | null) => {
    set((state) => {
      if (sessionId && !state.sessions.has(sessionId)) {
        const newSession = createInitialSessionData(sessionId);
        const newSessions = new Map(state.sessions);
        newSessions.set(sessionId, newSession);

        return {
          currentSessionId: sessionId,
          sessions: newSessions,
        };
      }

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
      const existingSession = state.sessions.get(sessionId);
      const session = existingSession || createInitialSessionData(sessionId);

      const updatedSession = {
        ...session,
        messageTree,
        lastAccessed: new Date(),
      };

      const newSessions = new Map(state.sessions);
      newSessions.set(sessionId, updatedSession);

      return {
        currentSessionId: sessionId,
        sessions: newSessions,
      };
    });
  },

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

      const updatedMessage = {
        ...message,
        currentFeedback: feedback as FeedbackType | null,
      };

      const newMessageTree = new Map(session.messageTree);
      newMessageTree.set(message.nodeId, updatedMessage);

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
    const session = get().sessions.get(sessionId);
    const otherAnswer =
      session !== undefined &&
      selectedMessageForDocDisplay !== null &&
      selectedMessageForDocDisplay !== session.selectedNodeIdForDocDisplay;
    get().updateSessionData(sessionId, {
      selectedNodeIdForDocDisplay: selectedMessageForDocDisplay,
      ...(otherAnswer && {
        rightPanel: rightPanelReducer(session.rightPanel, {
          type: "resetSourcesFilters",
        }),
      }),
    });
    const updated = get().sessions.get(sessionId);
    if (
      updated?.incognito === false &&
      selectedMessageForDocDisplay !== session?.selectedNodeIdForDocDisplay
    )
      saveRightPanel(sessionId, updated);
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
    if (
      session.incognito === false &&
      (rightPanel.proportion !== session.rightPanel.proportion ||
        rightPanel.mode !== session.rightPanel.mode ||
        rightPanel.tabs !== session.rightPanel.tabs ||
        rightPanel.activeId !== session.rightPanel.activeId ||
        rightPanel.history !== session.rightPanel.history)
    )
      saveRightPanel(currentSessionId, { ...session, rightPanel });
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

  initializeSession: (
    sessionId: string,
    backendSession?: BackendChatSession,
    toolOptionsVersion: number = 0
  ) => {
    const existingSession = get().sessions.get(sessionId);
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
      if (
        existingSession.incognito === undefined &&
        initialData.incognito === false
      )
        saveRightPanel(sessionId, existingSession);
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

/** The open chat's Sources search and filters, and nothing else of its panel. */
export const useCurrentSourcesFilters = () =>
  useChatSessionStore(
    useShallow((state) => {
      const panel =
        state.sessions.get(state.currentSessionId ?? "")?.rightPanel ??
        INITIAL_RIGHT_PANEL;
      return {
        search: panel.sourcesSearch,
        connectors: panel.sourcesConnectors,
        updated: panel.sourcesUpdated,
      };
    })
  );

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
