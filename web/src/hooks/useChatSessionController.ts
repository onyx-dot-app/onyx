"use client";

import { takeRecentChatShortcutTarget } from "@/lib/shortcuts/utils";
import { useEffect, useCallback, useState } from "react";
import { useSWRConfig } from "swr";
import { SWR_KEYS } from "@/lib/swr-keys";
import {
  nameChatSession,
  processRawChatHistory,
  patchMessageToBeLatest,
} from "@/app/app/services/lib";
import {
  getLatestMessageChain,
  type MessageTreeState,
  getMessageByMessageId,
  setMessageAsLatest,
  restoreIncognitoMessages,
} from "@/app/app/services/messageTree";
import {
  BackendChatSession,
  ChatSessionSharedStatus,
  type ChatState,
} from "@/app/app/types";
import {
  SEARCH_PARAM_NAMES,
  shouldSubmitOnLoad,
} from "@/app/app/services/searchParams";

import { useChatSessionStore } from "@/app/app/stores/useChatSessionStore";
import { useIncognito } from "@/providers/IncognitoProvider";
import { useUser } from "@/providers/UserProvider";
import {
  chatPageUrl,
  mergeLatestChatPage,
  reloadLatestChatPage,
} from "@/lib/chat/pagedSession";
import type { ProjectFile } from "@/lib/projects/types";
import { AppInputBarHandle } from "@/sections/input/AppInputBar";
import type { ErrorResponseBody } from "@/lib/fetcher";
import {
  followChatSession,
  prepareSavedChat,
  preserveFailedMessages,
} from "@/lib/chat/settleChatSession";
import { useTranslations } from "next-intl";
import { subscribeUrl } from "@opal/navigation";
import { useChatSessionQueue } from "@/lib/chat/hooks";
import { appPositionOf } from "@/lib/navigation/hooks";
import { startChatLoad } from "@/lib/chat/publishedFiles";
import { prefetchChatPage, takeChatPagePrefetch } from "@/lib/chat/prefetch";
import type { ComposedMessage } from "@/lib/chat/types";

interface UseChatSessionControllerProps {
  existingChatSessionId: string | null;
  searchParams: URLSearchParams;
  firstMessage?: string;

  setCurrentMessageFiles: (
    files: ProjectFile[] | ((prev: ProjectFile[]) => ProjectFile[])
  ) => void;

  chatSessionIdRef: React.RefObject<string | null>;
  loadedIdSessionRef: React.RefObject<string | null>;
  chatInputBarRef: React.RefObject<AppInputBarHandle | null>;
  isInitialLoad: React.RefObject<boolean>;
  submitOnLoadPerformed: React.RefObject<boolean>;

  refreshChatSessions: () => void;
  onSubmit: (
    params: ComposedMessage & {
      currentMessageFiles: ProjectFile[];
      isSeededChat?: boolean;
    }
  ) => Promise<void>;
}

export type SessionFetchError = {
  type: "not_found" | "access_denied" | "unknown";
  detail: string;
} | null;

function canLoadHistory(
  session:
    | { chatState: ChatState; abortController: AbortController }
    | undefined
) {
  return (
    !session ||
    session.chatState === "input" ||
    session.chatState === "uploading" ||
    session.chatState === "unconfirmed" ||
    session.abortController.signal.aborted
  );
}

export default function useChatSessionController({
  existingChatSessionId,
  searchParams,
  firstMessage,
  setCurrentMessageFiles,
  chatSessionIdRef,
  loadedIdSessionRef,
  chatInputBarRef,
  isInitialLoad,
  submitOnLoadPerformed: submitOnLoadPerformedRef,
  refreshChatSessions,
  onSubmit,
}: UseChatSessionControllerProps) {
  const { mutate: mutateCache } = useSWRConfig();
  const tReadiness = useTranslations("chat.readiness");
  const [reloadCount, setReloadCount] = useState(0);
  const [sessionFetchError, setSessionFetchError] =
    useState<SessionFetchError>(null);
  const updateSessionMessageTree = useChatSessionStore(
    (state) => state.updateSessionMessageTree
  );
  const setCurrentSession = useChatSessionStore(
    (state) => state.setCurrentSession
  );
  const initializeSession = useChatSessionStore(
    (state) => state.initializeSession
  );
  const updateCurrentChatSessionSharedStatus = useChatSessionStore(
    (state) => state.updateCurrentChatSessionSharedStatus
  );
  const updateCurrentSelectedNodeForDocDisplay = useChatSessionStore(
    (state) => state.updateCurrentSelectedNodeForDocDisplay
  );
  const { incognitoEnabled, setIncognitoEnabled, setIncognitoSessionId } =
    useIncognito();
  const { user } = useUser();
  // A saved message moves its chat to the top of the sidebar.
  const queue = useChatSessionQueue(
    !incognitoEnabled && !user?.is_anonymous_user,
    refreshChatSessions
  );

  // A chat that is already loaded shows in the render that follows the click;
  // the effect below would show it one render later. For another chat, the
  // request starts now and not after that render.
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- subscribes to browser URL changes and loads or shows the chat in the chat session store
  useEffect(
    () =>
      subscribeUrl(() => {
        const position = appPositionOf(
          window.location.pathname,
          new URLSearchParams(window.location.search)
        );
        if (position.location !== "chat") return;
        const store = useChatSessionStore.getState();
        const session = store.sessions.get(position.id);
        if (session?.isLoaded || !canLoadHistory(session)) {
          store.setCurrentSession(position.id);
        } else if (
          position.id === chatSessionIdRef.current &&
          session &&
          !session.historyLoad
        ) {
          // The kept page stays on a chat that failed to load, so its load
          // effect does not run again on a return.
          setReloadCount((count) => count + 1);
        } else {
          prefetchChatPage(position.id);
        }
      }),
    []
  );

  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- loads the chat session from the server into the chat session store when the session id changes
  useEffect(() => {
    const priorChatSessionId = chatSessionIdRef.current;
    const loadedSessionId = loadedIdSessionRef.current;
    chatSessionIdRef.current = existingChatSessionId;
    loadedIdSessionRef.current = existingChatSessionId;

    if (!takeRecentChatShortcutTarget(existingChatSessionId)) {
      chatInputBarRef.current?.focus();
    }

    const isCreatingNewSession =
      priorChatSessionId === null && existingChatSessionId !== null;
    const isSwitchingBetweenSessions =
      priorChatSessionId !== null &&
      existingChatSessionId !== priorChatSessionId;

    // Clear files on any session change; the composer restores the next
    // chat's draft files.
    if (isCreatingNewSession || isSwitchingBetweenSessions) {
      setCurrentMessageFiles([]);
    }

    const load = new AbortController();

    function finishLoad() {
      if (!existingChatSessionId) return;
      const store = useChatSessionStore.getState();
      if (store.sessions.get(existingChatSessionId)?.historyLoad === load) {
        store.updateSessionData(existingChatSessionId, { historyLoad: null });
      }
    }

    async function initialSessionFetch() {
      setSessionFetchError(null);

      if (existingChatSessionId === null) {
        setCurrentSession(null);

        updateCurrentChatSessionSharedStatus(ChatSessionSharedStatus.Private);

        if (
          shouldSubmitOnLoad(searchParams) &&
          !submitOnLoadPerformedRef.current
        ) {
          submitOnLoadPerformedRef.current = true;
          await onSubmit({
            message: firstMessage || "",
            mentions: [],
            currentMessageFiles: [],
          });
        }
        return;
      }

      // Set the current session first, then set fetching state to prevent intro flash
      setCurrentSession(existingChatSessionId);
      const store = useChatSessionStore.getState();
      const previous = store.sessions.get(existingChatSessionId);
      previous?.historyLoad?.abort();
      store.updateSessionData(existingChatSessionId, { historyLoad: load });

      const ownsFetch = () => {
        const store = useChatSessionStore.getState();
        const session = store.sessions.get(existingChatSessionId);
        return (
          !load.signal.aborted &&
          store.currentSessionId === existingChatSessionId &&
          session?.historyLoad === load &&
          canLoadHistory(session)
        );
      };

      const toolOptionsVersion = previous?.toolOptionsVersion ?? 0;
      const chatLoad = startChatLoad(previous?.messageTree);
      let response: Response;
      try {
        // Yield even without a save. A StrictMode remount can then cancel
        // this load before it consumes the document's one-use preload.
        await previous?.branchSave;
        if (!ownsFetch()) return;
        response = await (takeChatPagePrefetch(existingChatSessionId) ??
          fetch(chatPageUrl(existingChatSessionId), {
            signal: load.signal,
          }));
      } catch (error) {
        if (!ownsFetch()) return;
        console.error("Failed to fetch chat session", {
          chatSessionId: existingChatSessionId,
          error,
        });
        setSessionFetchError({
          type: "unknown",
          detail: "Failed to load chat session. Please check your connection.",
        });
        return;
      }

      if (!ownsFetch()) return;
      if (!response.ok) {
        let detail = "An unexpected error occurred.";
        try {
          const errorBody: ErrorResponseBody = await response.json();
          detail = errorBody.detail || detail;
        } catch {}
        const type =
          response.status === 404
            ? "not_found"
            : response.status === 403
              ? "access_denied"
              : "unknown";
        if (!ownsFetch()) return;
        setSessionFetchError({ type, detail });
        return;
      }

      const session: BackendChatSession = await response.json();
      if (!ownsFetch()) return;
      const chatSession = session;
      // Restore the incognito UI state on reload of a live incognito session.
      // The id must come back too, or a later upload would be sent with none
      // and land as an ordinary indexed file.
      const isIncognito = chatSession.incognito ?? false;
      setIncognitoEnabled(isIncognito);
      setIncognitoSessionId(isIncognito ? chatSession.chat_session_id : null);

      initializeSession(
        chatSession.chat_session_id,
        chatSession,
        toolOptionsVersion
      );
      // A branch selection supersedes the page's messages. The session
      // settings above still apply across branches.
      const localSession = useChatSessionStore
        .getState()
        .sessions.get(existingChatSessionId);
      if (!localSession || localSession.branchSave !== previous?.branchSave)
        return;
      const sessionOwner = localSession.abortController;
      const recovering =
        localSession.chatState === "unconfirmed" || sessionOwner.signal.aborted;
      const sessionBusy = Boolean(
        chatSession.is_processing || chatSession.current_stream
      );
      if (sessionBusy && localSession.chatState !== "cancelling") {
        store.updateChatState(existingChatSessionId, "streaming");
      }

      const localMessages = localSession.messageTree;
      let savedMessages: MessageTreeState;
      let hasOlderMessages = chatSession.has_older_messages ?? false;
      if (!recovering && !isIncognito && localMessages.size) {
        // A cached chat keeps the older pages it loaded, so a reopen does not
        // drop the rows its saved scroll position is on. An older page that
        // failed to load is retried.
        const merged = mergeLatestChatPage(chatSession, {
          messageTree: localMessages,
          hasOlderMessages:
            localSession.hasOlderMessages || localSession.olderMessagesFailed,
        });
        savedMessages = merged.messageTree;
        hasOlderMessages = merged.hasOlderMessages;
      } else {
        savedMessages = processRawChatHistory(
          chatSession.messages,
          chatSession.packets
        );
        if (recovering && localMessages.size) {
          savedMessages = isIncognito
            ? restoreIncognitoMessages(
                savedMessages,
                localMessages,
                chatSession.current_stream?.response_ids[0]
              )
            : preserveFailedMessages(savedMessages, localMessages);
        }
      }
      const currentStream = chatSession.current_stream;
      if (currentStream) {
        // Stop targets the accepted stream even when its output cannot be replayed.
        useChatSessionStore
          .getState()
          .updateSessionData(chatSession.chat_session_id, {
            sendAcknowledged: Promise.resolve(currentStream),
          });
      }
      const { messageTree: newMessageMap, replayStream } = prepareSavedChat(
        savedMessages,
        localMessages,
        currentStream
      );
      const newMessageHistory = getLatestMessageChain(newMessageMap);
      const localTip = getLatestMessageChain(localMessages).at(-1);

      // A new chat whose first turn failed keeps the error this tab shows.
      // Check the local tip, not the saved one: a saved chat that ends in an
      // error must still load, or the next send has no parent and branches
      // from the root, hiding the conversation.
      if (localTip?.type !== "error" || loadedSessionId != null) {
        const selected = localSession.selectedNodeIdForDocDisplay ?? null;
        const selectedMessageId =
          selected === null
            ? undefined
            : (localMessages.get(selected)?.messageId ?? selected);
        updateCurrentSelectedNodeForDocDisplay(
          (selectedMessageId === undefined
            ? undefined
            : getMessageByMessageId(newMessageMap, selectedMessageId)
                ?.nodeId) ??
            newMessageHistory[newMessageHistory.length - 1]?.nodeId ??
            null
        );

        useChatSessionStore
          .getState()
          .applyLoadedSession(
            chatSession.chat_session_id,
            chatSession,
            chatLoad,
            {
              messageTree: newMessageMap,
              hasOlderMessages,
              olderMessagesFailed: false,
            }
          );
        chatSessionIdRef.current = chatSession.chat_session_id;
      }

      finishLoad();

      if (
        replayStream !== null ||
        sessionBusy ||
        (localSession.chatState !== "input" &&
          localSession.chatState !== "uploading")
      ) {
        void followChatSession({
          sessionId: chatSession.chat_session_id,
          controller: sessionOwner,
          errorMessage: tReadiness("checkFailed"),
          mode: recovering ? "recovery" : "completion",
          stream: replayStream,
          messageMap: newMessageMap,
        });
      }

      if (
        newMessageHistory.length === 1 &&
        !submitOnLoadPerformedRef.current &&
        searchParams?.get(SEARCH_PARAM_NAMES.SEEDED) === "true"
      ) {
        submitOnLoadPerformedRef.current = true;

        const seeded = newMessageHistory[0];
        if (!seeded?.message) {
          return;
        }

        await onSubmit({
          message: seeded.message,
          mentions: seeded.mentions ?? [],
          isSeededChat: true,
          currentMessageFiles: [],
        });
        if (!chatSession.description) {
          await nameChatSession(existingChatSessionId);
          refreshChatSessions();
        }
      } else if (newMessageHistory.length >= 2 && !chatSession.description) {
        await nameChatSession(existingChatSessionId);
        refreshChatSessions();
      }
    }

    const existingChatSession = existingChatSessionId
      ? useChatSessionStore.getState().sessions.get(existingChatSessionId)
      : undefined;

    if (canLoadHistory(existingChatSession)) {
      void initialSessionFetch()
        .finally(finishLoad)
        .catch((error: unknown) => {
          // Only the cancelled request ends quietly; other failures surface.
          if (
            !load.signal.aborted ||
            !(error instanceof Error && error.name === "AbortError")
          )
            throw error;
        });
    } else {
      setCurrentSession(existingChatSessionId);
    }
    return () => {
      load.abort();
      finishLoad();
    };
  }, [
    existingChatSessionId,
    searchParams?.get(SEARCH_PARAM_NAMES.AGENT_ID),
    reloadCount,
  ]);

  const onMessageSelection = useCallback(
    (nodeId: number) => {
      updateCurrentSelectedNodeForDocDisplay(nodeId);
      const currentMessageTree = useChatSessionStore
        .getState()
        .sessions.get(
          useChatSessionStore.getState().currentSessionId || ""
        )?.messageTree;

      if (currentMessageTree) {
        const newMessageTree = setMessageAsLatest(currentMessageTree, nodeId);
        const currentSessionId =
          useChatSessionStore.getState().currentSessionId;
        if (currentSessionId) {
          updateSessionMessageTree(currentSessionId, newMessageTree);
        }

        const message = currentMessageTree.get(nodeId);

        if (message?.messageId) {
          // Makes actual API call to set message as latest in the DB so we can
          // edit this message and so it sticks around on page reload
          const saved = patchMessageToBeLatest(message.messageId);
          if (currentSessionId)
            useChatSessionStore
              .getState()
              .trackBranchSave(currentSessionId, saved);

          // A branch's messages below the selected one may not be loaded yet.
          // Once the server has the new branch, load its last page.
          const branch = getLatestMessageChain(newMessageTree);
          const nextId = branch[branch.length - 1]?.latestChildNodeId;
          void saved
            .then(async (response) => {
              if (!response.ok) {
                console.error("Failed to save the selected branch", {
                  messageId: message.messageId,
                  status: response.status,
                });
                return;
              }
              if (!currentSessionId) return;
              if (nextId != null && !newMessageTree.has(nextId)) {
                await reloadLatestChatPage(currentSessionId);
              }
              await mutateCache(SWR_KEYS.chatSessionStatus(currentSessionId));
            })
            .catch((error: unknown) => {
              console.error("Could not refresh the selected branch", error);
            });
        } else {
          console.error("Message has no messageId", nodeId);
        }
      }
    },
    [
      updateCurrentSelectedNodeForDocDisplay,
      updateSessionMessageTree,
      mutateCache,
    ]
  );

  return {
    onMessageSelection,
    sessionFetchError,
    queue,
  };
}
