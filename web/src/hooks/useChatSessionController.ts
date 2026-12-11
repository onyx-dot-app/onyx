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
  getMessageByMessageId,
  setMessageAsLatest,
  restoreIncognitoMessages,
} from "@/app/app/services/messageTree";
import { BackendChatSession, ChatSessionSharedStatus } from "@/app/app/types";
import {
  SEARCH_PARAM_NAMES,
  shouldSubmitOnLoad,
} from "@/app/app/services/searchParams";

import {
  useChatSessionStore,
  useCurrentMessageHistory,
} from "@/app/app/stores/useChatSessionStore";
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
import type { Route } from "next";
import { subscribeUrl, useNavigation } from "@opal/navigation";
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
      deepResearch: boolean;
      isSeededChat?: boolean;
    }
  ) => Promise<void>;
}

export type SessionFetchError = {
  type: "not_found" | "access_denied" | "unknown";
  detail: string;
} | null;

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
  const navigation = useNavigation();
  const { mutate: mutateCache } = useSWRConfig();
  const tReadiness = useTranslations("chat.readiness");
  const [reloadCount, setReloadCount] = useState(0);
  const [sessionFetchError, setSessionFetchError] =
    useState<SessionFetchError>(null);
  const updateSessionAndMessageTree = useChatSessionStore(
    (state) => state.updateSessionAndMessageTree
  );
  const updateSessionMessageTree = useChatSessionStore(
    (state) => state.updateSessionMessageTree
  );
  const setIsFetchingChatMessages = useChatSessionStore(
    (state) => state.setIsFetchingChatMessages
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
  const currentChatState = useChatSessionStore(
    (state) =>
      state.sessions.get(state.currentSessionId || "")?.chatState || "input"
  );
  const currentChatHistory = useCurrentMessageHistory();
  const chatSessions = useChatSessionStore((state) => state.sessions);
  const { incognitoEnabled, setIncognitoEnabled, setIncognitoSessionId } =
    useIncognito();
  const { user } = useUser();
  const queue = useChatSessionQueue(
    !incognitoEnabled && !user?.is_anonymous_user
  );

  // A chat that is already loaded shows in the render that follows the click;
  // the effect below would show it one render later. For another chat, the
  // request starts now and not after that render.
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
        if (session?.isLoaded) {
          store.setCurrentSession(position.id);
        } else if (
          position.id === chatSessionIdRef.current &&
          session &&
          !session.isFetchingChatMessages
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
            deepResearch: false,
          });
        }
        return;
      }

      // Set the current session first, then set fetching state to prevent intro flash
      setCurrentSession(existingChatSessionId);
      setIsFetchingChatMessages(existingChatSessionId, true);

      const fetchOwner = useChatSessionStore
        .getState()
        .sessions.get(existingChatSessionId)?.abortController;
      const ownsFetch = () => {
        const store = useChatSessionStore.getState();
        return (
          !load.signal.aborted &&
          store.currentSessionId === existingChatSessionId &&
          store.sessions.get(existingChatSessionId)?.abortController ===
            fetchOwner
        );
      };

      const toolOptionsVersion =
        useChatSessionStore.getState().sessions.get(existingChatSessionId)
          ?.toolOptionsVersion ?? 0;
      const chatLoad = startChatLoad(
        useChatSessionStore.getState().sessions.get(existingChatSessionId)
          ?.messageTree
      );
      let response: Response;
      try {
        response = await (takeChatPagePrefetch(existingChatSessionId) ??
          fetch(chatPageUrl(existingChatSessionId), {
            signal: load.signal,
          }));
      } catch (error) {
        if (!ownsFetch()) return;
        setIsFetchingChatMessages(existingChatSessionId, false);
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
        setIsFetchingChatMessages(existingChatSessionId, false);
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

      // Ensure the current session is set to the actual session ID from the response
      setCurrentSession(chatSession.chat_session_id);

      initializeSession(
        chatSession.chat_session_id,
        chatSession,
        toolOptionsVersion
      );
      const sessionOwner = useChatSessionStore
        .getState()
        .sessions.get(chatSession.chat_session_id)?.abortController;
      const recovering =
        useChatSessionStore.getState().sessions.get(chatSession.chat_session_id)
          ?.chatState === "unconfirmed" ||
        Boolean(sessionOwner?.signal.aborted);
      const sessionBusy = Boolean(
        chatSession.is_processing || chatSession.current_stream
      );
      if (sessionBusy) {
        const store = useChatSessionStore.getState();
        if (
          store.sessions.get(chatSession.chat_session_id)?.chatState !==
          "cancelling"
        ) {
          store.updateChatState(chatSession.chat_session_id, "streaming");
        }
      }

      const localSession = useChatSessionStore
        .getState()
        .sessions.get(chatSession.chat_session_id);
      const localMessages = localSession?.messageTree;
      let savedMessages = processRawChatHistory(
        chatSession.messages,
        chatSession.packets
      );
      let hasOlderMessages = chatSession.has_older_messages ?? false;
      if (!recovering && !isIncognito && localSession && localMessages?.size) {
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
      } else if (recovering && localMessages?.size) {
        savedMessages = isIncognito
          ? restoreIncognitoMessages(
              savedMessages,
              localMessages,
              chatSession.current_stream?.response_ids[0]
            )
          : preserveFailedMessages(savedMessages, localMessages);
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
      const localTip = localMessages
        ? getLatestMessageChain(localMessages).at(-1)
        : undefined;

      // A new chat whose first turn failed keeps the error this tab shows.
      // Check the local tip, not the saved one: a saved chat that ends in an
      // error must still load, or the next send has no parent and branches
      // from the root, hiding the conversation.
      if (
        (localTip?.type !== "error" || loadedSessionId != null) &&
        !(
          currentChatState == "toolBuilding" ||
          currentChatState == "streaming" ||
          currentChatState == "loading" ||
          currentChatState == "cancelling"
        )
      ) {
        const selected = localSession?.selectedNodeIdForDocDisplay ?? null;
        const selectedMessageId =
          selected === null
            ? undefined
            : (localMessages?.get(selected)?.messageId ?? selected);
        updateCurrentSelectedNodeForDocDisplay(
          (selectedMessageId === undefined
            ? undefined
            : getMessageByMessageId(newMessageMap, selectedMessageId)
                ?.nodeId) ??
            newMessageHistory[newMessageHistory.length - 1]?.nodeId ??
            null
        );

        updateSessionAndMessageTree(chatSession.chat_session_id, newMessageMap);
        useChatSessionStore
          .getState()
          .applyLoadedSession(
            chatSession.chat_session_id,
            chatSession,
            chatLoad,
            {
              hasOlderMessages,
              olderMessagesFailed: false,
            }
          );
        chatSessionIdRef.current = chatSession.chat_session_id;
      }

      setIsFetchingChatMessages(chatSession.chat_session_id, false);

      if (
        sessionOwner &&
        (replayStream !== null ||
          sessionBusy ||
          useChatSessionStore
            .getState()
            .sessions.get(chatSession.chat_session_id)?.chatState !== "input")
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
          deepResearch: false,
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

    // SKIP_RELOAD is used after completing the first message in a new session.
    // We don't need to re-fetch at that point, we have everything we need.
    // For safety, we should always re-fetch if there are no messages in the chat history.
    if (
      !searchParams?.get(SEARCH_PARAM_NAMES.SKIP_RELOAD) ||
      currentChatHistory.length === 0
    ) {
      const existingChatSession = existingChatSessionId
        ? chatSessions.get(existingChatSessionId)
        : null;

      if (
        !existingChatSession?.chatState ||
        existingChatSession.chatState === "input" ||
        existingChatSession.chatState === "unconfirmed" ||
        existingChatSession.abortController.signal.aborted
      ) {
        void initialSessionFetch().catch((error: unknown) => {
          // Only the cancelled request ends quietly; other failures surface.
          if (
            !load.signal.aborted ||
            !(error instanceof Error && error.name === "AbortError")
          )
            throw error;
        });
      } else {
        // no need to fetch if the chat session is currently streaming (it would be )
        // out of date).
        // this means that the user kicked off a message, switched to a different
        // chat, and then switched back.
        setCurrentSession(existingChatSessionId);
      }
    } else {
      // Remove SKIP_RELOAD param without triggering a page reload
      const currentSearchParams = new URLSearchParams(searchParams?.toString());
      if (currentSearchParams.has(SEARCH_PARAM_NAMES.SKIP_RELOAD)) {
        currentSearchParams.delete(SEARCH_PARAM_NAMES.SKIP_RELOAD);
        const newUrl = `${window.location.pathname}${
          currentSearchParams.toString()
            ? "?" + currentSearchParams.toString()
            : ""
        }`;
        // SAFETY: the current pathname with its query trimmed is a page of
        // the app.
        navigation.go(newUrl as Route, { replace: true, shallow: true });
      }
    }

    return () => load.abort();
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
