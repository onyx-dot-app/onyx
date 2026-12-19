"use client";

import { useNavigation, usePathname, useSearchParams } from "@opal/navigation";
import {
  buildChatUrl,
  nameChatSession,
  setPreferredResponse,
  updateLlmOverrideForChatSession,
} from "@/app/app/services/lib";
import {
  applyPreferredResponse,
  chooseImplicitPreferred,
  getMostVisibleResponseId,
  getUnresolvedMultiModelTurn,
} from "@/lib/timeline/chat/message/multiModel";
import { StreamStopInfo } from "@/lib/search/types";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { Route } from "next";
import { getNewSessionNavigation } from "@/lib/navigation/hooks";
import {
  getLatestMessageChain,
  messageTreeAfterRejectedSend,
  MessageTreeState,
  upsertMessages,
  SYSTEM_NODE_ID,
  buildImmediateMessages,
  buildEmptyMessage,
} from "@/app/app/services/messageTree";
import { MinimalAgent } from "@/lib/agents/types";
import { SEARCH_PARAM_NAMES } from "@/app/app/services/searchParams";
import { OnyxDocument } from "@/lib/search/types";
import { LlmManager } from "@/lib/hooks";
import {
  BackendMessage,
  ChatFileType,
  CitationMap,
  ChatStream,
  FileChatDisplay,
  FileDescriptor,
  Message,
  MessageResponseIDInfo,
  MultiModelMessageResponseIDInfo,
  RegenerationState,
  RetrievalType,
  StreamingError,
  ToolCallMetadata,
  UserKnowledgeFilePacket,
} from "@/app/app/types";
import { StreamStopReason } from "@/lib/search/types";
import { chatSendTarget, MOCK_CHAT_OPTIONS } from "@/lib/dev/chatPolicy";
import { createChatSession, endIncognitoSession } from "@/app/app/services/lib";
import {
  getFinalLLM,
  modelSupportsImageInput,
  structureValue,
} from "@/lib/languageModels/utils";
import {
  CurrentMessageFIFO,
  updateCurrentMessageFIFO,
} from "@/app/app/services/currentMessageFIFO";
import { useChatSearchFiltersRequest } from "@/lib/searchFilters/hooks";
import { toast } from "@opal/layouts";
import { isStillOnLocation } from "@/app/app/services/submitLocation";
import { locationKey } from "@/lib/routes";
import { useTranslations } from "next-intl";
import { track, AnalyticsEvent } from "@/lib/analytics/utils";
import { getExtensionContext } from "@/lib/extension/utils";
import { getChromeContext } from "@/lib/extension/chromeContext";
import { openAgentBrowser } from "@/lib/chat/browser/agentBrowser";
import {
  dropUnsavedChrome,
  keepUnsavedChrome,
  takeNewChatChrome,
  unsavedChrome,
  useNewChatChrome,
} from "@/lib/chat/browser/chromeChoice";
import { setChromeSwitch } from "@/lib/chat/browser/api";
import useChatSessions from "@/hooks/useChatSessions";
import {
  agentChipChoice,
  setAgentChip,
  usePinnedAgents,
} from "@/lib/agents/hooks";
import {
  useChatSessionStore,
  useCurrentMessageTree,
  useCurrentMessageHistory,
  type SessionError,
} from "@/app/app/stores/useChatSessionStore";
import { packetRecipient } from "@/lib/chat/packetReads";
import { isBrowserOpenStart } from "@/lib/chat/browser/stream";
import { Packet, MessageStart } from "@/app/app/services/streamingModels";
import { SelectedModel } from "@/sections/model-selector/MultiModelSelector";
import {
  flushToolOptions,
  type ToolConfigurationHandle,
} from "@/lib/tools/hooks";
import { effectiveChatPreference } from "@/lib/tools/chat";
import { ProjectFile, useProjectsContext } from "@/lib/projects/providers";
import { useIncognito } from "@/providers/IncognitoProvider";
import { projectsFileToFileDescriptor } from "@/lib/projects/utils";
import {
  claimStreamReader,
  releaseStreamReader,
  writesAnswer,
  settleChatSession,
} from "@/lib/chat/settleChatSession";
import type { ComposedMessage, UnsentMessage } from "@/lib/chat/types";
import { agentMentionOf, withAgentMention } from "@/lib/chat/mentions";
import {
  stopChatSession,
  STOP_BEFORE_DISPATCH,
} from "@/lib/chat/stopChatSession";
import { useShowPendingRequest } from "@/lib/chat/hooks";

const SYSTEM_MESSAGE_ID = -3;

// `mentions` is what the question tagged. An edit sends the recorded mentions
// its new text still has; a resend or regeneration sends the question's
// recorded mentions.
export interface OnSubmitProps extends ComposedMessage {
  currentMessageFiles: ProjectFile[];

  messageIdToResend?: number;
  queryOverride?: string;
  isSeededChat?: boolean;
  regenerationRequest?: RegenerationRequest | null;
  // Additional context injected into the LLM call but not stored/shown in chat.
  additionalContext?: string;
  /** When 2+ models, triggers multi-model parallel generation via backend. */
  selectedModels?: SelectedModel[];
  /**
   * Text from outside the composer, such as a visual's message: the send
   * leaves the composer as it is, and a send that fails before it starts
   * gives the text back here instead of to the composer.
   */
  returnTo?: (unsent: UnsentMessage) => void;
  /** Clear the composer only after the synchronous submission checks pass. */
  onAccepted?: () => void;
}

interface RegenerationRequest {
  messageId: number;
  parentMessage: Message;
}

interface UseChatControllerProps {
  llmManager: LlmManager;
  /** Owned by the surface, so the input bar and this read the same one. */
  toolConfiguration: ToolConfigurationHandle;
  activeAgent: MinimalAgent | undefined;
  /** The agent a new chat is created with. Defaults to `activeAgent`. */
  sessionAgent?: MinimalAgent;
  availableAgents: MinimalAgent[];
  existingChatSessionId: string | null;
  searchParams: URLSearchParams;
  resetInputBar: () => void;
  /** Puts a question back after a send fails before it starts. */
  restoreInputBar: (unsent: UnsentMessage) => void;
}

export default function useChatController({
  llmManager,
  toolConfiguration,
  availableAgents,
  activeAgent,
  sessionAgent = activeAgent,
  existingChatSessionId,
  resetInputBar,
  restoreInputBar,
}: UseChatControllerProps) {
  const t = useTranslations("chat.app");
  const tDev = useTranslations("devMode");
  const tHandoff = useTranslations("chat.agentHandoff");
  const searchFilters = useChatSearchFiltersRequest(
    activeAgent,
    toolConfiguration.filters
  );
  const pathname = usePathname();
  const searchParams = useSearchParams();
  const navigation = useNavigation();
  const { refreshChatSessions, addPendingChatSession } = useChatSessions();
  const { pinnedAgents, togglePinnedAgent } = usePinnedAgents();
  const { fetchProjects, setCurrentMessageFiles, beginUpload } =
    useProjectsContext();
  const { incognitoEnabledRef, incognitoSessionId, incognitoSessionIdRef } =
    useIncognito();

  // Use selectors to access only the specific fields we need
  const currentSessionId = useChatSessionStore(
    (state) => state.currentSessionId
  );
  const sessions = useChatSessionStore((state) => state.sessions);

  // Store actions - these don't cause re-renders
  const updateChatStateAction = useChatSessionStore(
    (state) => state.updateChatState
  );
  const updateRegenerationStateAction = useChatSessionStore(
    (state) => state.updateRegenerationState
  );
  const updateCanContinueAction = useChatSessionStore(
    (state) => state.updateCanContinue
  );
  const createSession = useChatSessionStore((state) => state.createSession);
  const setCurrentSession = useChatSessionStore(
    (state) => state.setCurrentSession
  );
  const updateSessionMessageTree = useChatSessionStore(
    (state) => state.updateSessionMessageTree
  );
  const updateSubmittedMessage = useChatSessionStore(
    (state) => state.updateSubmittedMessage
  );
  const updateSelectedNodeForDocDisplay = useChatSessionStore(
    (state) => state.updateSelectedNodeForDocDisplay
  );
  const setUncaughtError = useChatSessionStore(
    (state) => state.setUncaughtError
  );
  const setLoadingError = useChatSessionStore((state) => state.setLoadingError);
  const setAbortController = useChatSessionStore(
    (state) => state.setAbortController
  );
  const setIsReady = useChatSessionStore((state) => state.setIsReady);
  const setStreamingStartTime = useChatSessionStore(
    (state) => state.setStreamingStartTime
  );

  const currentMessageTree = useCurrentMessageTree();
  const currentMessageHistory = useCurrentMessageHistory();
  const tReadiness = useTranslations("chat.readiness");
  const showPendingRequest = useShowPendingRequest();

  const navigatingAway = useRef(false);

  useEffect(() => {
    if (currentSessionId) {
      // Keep track of current session ID for internal use
    }
  }, [currentSessionId]);

  const getCurrentSessionId = (): string => {
    return currentSessionId || existingChatSessionId || "";
  };

  const updateRegenerationState = (
    newState: RegenerationState | null,
    sessionId?: string | null
  ) => {
    const targetSessionId = sessionId || getCurrentSessionId();
    if (targetSessionId) {
      updateRegenerationStateAction(targetSessionId, newState);
    }
  };

  const resetRegenerationState = (sessionId?: string | null) => {
    updateRegenerationState(null, sessionId);
  };

  const updateCanContinue = (newState: boolean, sessionId?: string | null) => {
    const targetSessionId = sessionId || getCurrentSessionId();
    if (targetSessionId) {
      updateCanContinueAction(targetSessionId, newState);
    }
  };

  const handleNewSessionNavigation = (chatSessionId: string) => {
    const newUrl = buildChatUrl(searchParams, chatSessionId, null);

    // Navigate immediately if still on chat page
    // For NRF pages (/chat/nrf, /chat/nrf/side-panel), don't navigate immediately
    // Let the streaming complete inline, then the user can continue chatting there
    const isOnChatPage = pathname === "/app";

    if (isOnChatPage && !navigatingAway.current) {
      // SAFETY: buildChatUrl with search=false builds `/app?...`. AppPage
      // renders the query itself, so writing the URL is the whole switch.
      navigation.go(newUrl as Route, { scroll: false, shallow: true });
    }

    // Refresh sidebar - the chat was already optimistically added via addPendingChatSession
    // so it will show as "New Chat". This refresh ensures we get the latest server state
    // and will be called again after naming completes.
    refreshChatSessions();
    fetchProjects();
  };

  const handleNewSessionNaming = async (chatSessionId: string) => {
    // Wait 200ms before naming (gives backend time to process)
    // There is some delay here since we might get a "finished" response from the backend
    // before the ChatSession is written to the database.
    // TODO: remove this delay once we have a way to know when the ChatSession
    // is written to the database.
    await new Promise((resolve) => setTimeout(resolve, 200));

    try {
      const response = await nameChatSession(chatSessionId);

      if (!response.ok) {
        console.error("Failed to name chat session, status:", response.status);
        refreshChatSessions();
        fetchProjects();
        return;
      }
    } catch (error) {
      console.error("Failed to name chat session:", error);
    } finally {
      await refreshChatSessions();
      await fetchProjects();
    }
  };

  const upsertToCompleteMessageTree = ({
    messages,
    chatSessionId,
    completeMessageTreeOverride,
    makeLatestChildMessage = false,
  }: {
    messages: Message[];
    chatSessionId: string;
    // if calling this function repeatedly with short delay, stay may not update in time
    // and result in weird behavipr
    completeMessageTreeOverride?: MessageTreeState | null;
    oldIds?: number[] | null;
    makeLatestChildMessage?: boolean;
  }) => {
    let currentMessageTreeToUse =
      completeMessageTreeOverride ||
      (chatSessionId !== undefined &&
        sessions.get(chatSessionId)?.messageTree) ||
      currentMessageTree ||
      new Map<number, Message>();

    const newCompleteMessageTree = upsertMessages(
      currentMessageTreeToUse,
      messages,
      makeLatestChildMessage
    );

    updateSessionMessageTree(chatSessionId, newCompleteMessageTree);

    return newCompleteMessageTree;
  };

  const stopGenerating = useCallback(async () => {
    try {
      await stopChatSession(getCurrentSessionId(), tReadiness("checkFailed"));
    } catch (error) {
      console.error("Failed to stop chat session:", error);
      toast.error(tReadiness("stopFailed"));
    }
  }, [currentSessionId, existingChatSessionId, tReadiness]);

  const onSubmit = useCallback(
    async ({
      message,
      currentMessageFiles,
      mentions,
      messageIdToResend,
      queryOverride,
      isSeededChat,
      regenerationRequest,
      additionalContext,
      selectedModels: requestedModels,
      returnTo,
      onAccepted,
    }: OnSubmitProps) => {
      const submissionStore = useChatSessionStore.getState();
      const target = chatSendTarget(
        existingChatSessionId,
        submissionStore.currentSessionId
      );
      if (
        target === "blocked" ||
        (target === "mock" && (currentMessageFiles.length || mentions.length))
      ) {
        if (target === "mock") toast.error(tDev("textOnly"));
        (returnTo ?? restoreInputBar)({
          message,
          mentions,
          files: currentMessageFiles,
        });
        return;
      }
      const isLive = target === "live";
      const selectedModels = isLive ? requestedModels : undefined;
      if (
        (submissionStore.sessions.get(getCurrentSessionId())?.chatState ??
          "input") !== "input"
      ) {
        // A busy chat sends nothing; text from outside the composer goes
        // back to its sender.
        returnTo?.({ message, mentions, files: currentMessageFiles });
        return;
      }
      onAccepted?.();
      const newSessionAtSubmit = getNewSessionNavigation();
      const chipAtSubmit = agentChipChoice();
      const stillOnComposer = () =>
        getNewSessionNavigation() === newSessionAtSubmit;
      const controller = new AbortController();
      const submissionSessionId = getCurrentSessionId();
      if (submissionSessionId) {
        submissionStore.setAbortController(submissionSessionId, controller);
      }
      // Read at submit time so no caller can capture a stale value.
      const incognito = incognitoEnabledRef.current ?? false;
      // A new message names the chip's agent; an edit or a regeneration
      // resends its question's own.
      const turnAgentId =
        activeAgent?.id !== sessionAgent?.id && !incognito
          ? activeAgent?.id
          : null;
      const resent = messageIdToResend !== undefined || !!regenerationRequest;
      const sentMentions = resent
        ? mentions
        : withAgentMention(mentions, turnAgentId);
      const requestAgentId =
        (resent ? agentMentionOf(mentions)?.persona_id : turnAgentId) ??
        sessionAgent?.id;
      const ownToolChoices =
        !!activeAgent && toolConfiguration.agentId === requestAgentId;
      const restoreSubmittedInput = () => {
        if ((incognitoEnabledRef.current ?? false) !== incognito) return;
        const unsent: UnsentMessage = {
          message,
          mentions,
          files: currentMessageFiles,
        };
        if (messageIdToResend !== undefined && !regenerationRequest)
          unsent.messageIdToResend = messageIdToResend;
        (returnTo ?? restoreInputBar)(unsent);
      };
      const isMultiModel =
        !regenerationRequest && (selectedModels?.length ?? 0) >= 2;
      const projectId = searchParams.get(SEARCH_PARAM_NAMES.PROJECT_ID);
      const startUrl = locationKey(pathname, searchParams.toString());

      updateSubmittedMessage(getCurrentSessionId(), message);

      navigatingAway.current = false;
      let frozenSessionId = getCurrentSessionId();
      updateCanContinue(false, frozenSessionId);
      setUncaughtError(frozenSessionId, null);
      setLoadingError(frozenSessionId, null);

      let currentMessageTreeLocal =
        currentMessageTree || new Map<number, Message>();
      const currentHistory = getLatestMessageChain(currentMessageTreeLocal);

      // Auto-pin the agent to sidebar when sending a message if not already pinned
      if (activeAgent) {
        const isAlreadyPinned = pinnedAgents.some(
          (agent) => agent.id === activeAgent.id
        );
        if (!isAlreadyPinned) {
          togglePinnedAgent(activeAgent, true).catch((err) => {
            console.error("Failed to auto-pin agent:", err);
          });
        }
      }

      // The side panel's window and tab when the user sent, not after the
      // awaits below. A panel that has not reported yet takes its first
      // report, read again before the request goes out.
      const extension = isLive ? getExtensionContext() : null;
      const inSidePanel = extension?.context === "side_panel";
      let sentChromeContext = inSidePanel ? getChromeContext() : null;
      let currChatSessionId: string;
      // A new chat's "Your Chrome" choice that its server switch lacks
      let newChatBrowser: "chrome" | "sandbox" | null = null;
      // Check both the prop and the store's currentSessionId to determine if this is a new session
      // For pages like NRF where existingChatSessionId is always null, we need to check if
      // we already have a session from a previous message
      const isNewSession = existingChatSessionId === null && !currentSessionId;

      const searchParamBasedChatSessionName =
        searchParams?.get(SEARCH_PARAM_NAMES.TITLE) || null;
      // Auto-name only once, after the first agent response, and only when the chat isn't
      // already explicitly named (e.g. `?title=...`).
      const hadAnyUserMessagesBeforeSubmit = currentHistory.some(
        (m) => m.type === "user"
      );
      if (isNewSession) {
        // The new chat's "Your Chrome" choice when the user sent; another
        // composer cannot change it during the awaits below.
        newChatBrowser = inSidePanel ? null : takeNewChatChrome();
        // There is no incognito agent chat, so incognito pins the default
        // assistant regardless of any selected agent.
        // The caller already cleared the input bar, so a failure here must
        // give the message back instead of dropping it.
        try {
          currChatSessionId = await createChatSession(
            incognito ? 0 : sessionAgent?.id || 0,
            searchParamBasedChatSessionName,
            projectId ? parseInt(projectId) : null,
            incognito,
            incognito ? incognitoSessionId : null
          );
        } catch (error) {
          console.error("Failed to create chat session:", error);
          toast.error(t("createSessionFailed.toast"));
          // The user moved to a different page while the request was pending.
          // Do not take them back or put the message into that page.
          if (
            !stillOnComposer() ||
            !isStillOnLocation([startUrl], window.location)
          ) {
            return;
          }
          restoreSubmittedInput();
          // The composer gets its choice back with the message, unless the
          // user chose again meanwhile.
          if (
            newChatBrowser !== null &&
            useNewChatChrome.getState().on === undefined
          )
            useNewChatChrome.getState().set(newChatBrowser === "chrome");
          return;
        }
        // Saved to the chat now, so a rejected or retried first message
        // keeps it; the first message carries it if the save fails.
        if (newChatBrowser !== null) {
          const choice = newChatBrowser;
          try {
            await setChromeSwitch(currChatSessionId, choice === "chrome");
            newChatBrowser = null;
          } catch (error) {
            console.error("Could not save the chat's Chrome switch", error);
            // Kept for this send and a retry, which no longer starts a new
            // chat. A newer save of the switch replaces it.
            keepUnsavedChrome(currChatSessionId, choice);
            newChatBrowser = null;
          }
        }

        if (
          incognito &&
          (controller.signal.aborted ||
            !stillOnComposer() ||
            !incognitoEnabledRef.current ||
            // Back/forward restore or a new private session replaced the one
            // this send created its chat for.
            incognitoSessionIdRef.current !== incognitoSessionId ||
            !isStillOnLocation([startUrl], window.location))
        ) {
          try {
            await endIncognitoSession(currChatSessionId);
          } catch (error) {
            console.error("Failed to end abandoned incognito session:", error);
          }
          return;
        }
        if (controller.signal.aborted) return;

        // This send is what created the chat, so the configuration chosen for
        // it moves onto the session before the id reaches the composer.
        toolConfiguration.handOffTo(currChatSessionId);

        // Optimistically add the new chat session to the sidebar cache so
        // "New Chat" appears immediately. Incognito sessions are excluded: they
        // must never show in the sidebar, and the server filters them out too.
        if (!incognito) {
          // The chip is one shared choice: a pick made since this send
          // belongs to another composer.
          if (agentChipChoice() === chipAtSubmit) {
            setAgentChip(currChatSessionId, turnAgentId ?? null);
          }
          addPendingChatSession({
            chatSessionId: currChatSessionId,
            personaId: sessionAgent?.id || 0,
            projectId: projectId ? parseInt(projectId) : null,
          });
        }

        // The project's chat list is how the app answers "is this chat inside a
        // project" once `projectId` leaves the URL. Without this the new chat is
        // missing from that list until the next revalidation, and the cache is
        // configured not to revalidate on stale or focus.
        if (projectId) {
          void fetchProjects();
        }
      } else {
        currChatSessionId =
          existingChatSessionId || (currentSessionId as string);
      }
      frozenSessionId = currChatSessionId;
      // update the selected model for the chat session if one is specified so that
      // it persists across page reloads. Do not `await` here so that the message
      // request can continue and this will just happen in the background.
      // NOTE: only set the model override for the chat session once we send a
      // message with it. If the user switches models and then starts a new
      // chat session, it is unexpected for that model to be used when they
      // return to this session the next day.
      // A model that the chip's agent brought stays off the chat, so removing
      // the chip returns to the chat's model. This covers an edit sent while
      // the chip shows.
      const finalLLM = llmManager.currentLlm;
      // The composer's model is for the chip's agent. A resent question of
      // another agent names no model, so the chat's model or that agent's
      // own default answers it.
      const noModel =
        isMultiModel ||
        (resent &&
          llmManager.activeAgent !== null &&
          llmManager.activeAgent.id !== requestAgentId);
      if (isLive && !agentMentionOf(sentMentions) && turnAgentId == null)
        updateLlmOverrideForChatSession(
          currChatSessionId,
          structureValue(
            finalLLM.name || "",
            finalLLM.provider || "",
            finalLLM.modelName || "",
            finalLLM.modelConfigurationId
          )
        );

      // Publish the first send as a live session before the URL or the
      // composer can observe it. There is no earlier history to load.
      if (isNewSession) {
        createSession(currChatSessionId, {
          incognito,
          isLoaded: true,
          abortController: controller,
          chatState: "loading",
        });
      } else if (submissionSessionId !== currChatSessionId) {
        setAbortController(currChatSessionId, controller);
      }
      if (stillOnComposer()) setCurrentSession(currChatSessionId);

      const shouldAutoNameChatSessionAfterResponse =
        isLive &&
        !searchParamBasedChatSessionName &&
        !hadAnyUserMessagesBeforeSubmit &&
        !sessions.get(currChatSessionId)?.description;

      const messageToResend =
        messageIdToResend === undefined
          ? undefined
          : currentHistory.find(
              (message) => message.messageId === messageIdToResend
            );
      if (messageIdToResend && regenerationRequest) {
        updateRegenerationState(
          { regenerating: true, finalMessageIndex: messageIdToResend + 1 },
          frozenSessionId
        );
      }
      const messageToResendParent =
        messageToResend?.parentNodeId !== null &&
        messageToResend?.parentNodeId !== undefined
          ? currentMessageTreeLocal.get(messageToResend.parentNodeId)
          : null;
      const messageToResendIndex = messageToResend
        ? currentHistory.indexOf(messageToResend)
        : null;

      if (!messageToResend && messageIdToResend !== undefined) {
        toast.error(
          "Failed to re-send message - please refresh the page and try again."
        );
        resetRegenerationState(frozenSessionId);
        updateChatStateAction(frozenSessionId, "input");
        return;
      }

      let currMessage = regenerationRequest
        ? messageToResend?.message || message
        : message;

      // A resent message sends the files the caller passes. A file kept from
      // the original keeps its original descriptor.
      const originalFiles = new Map(
        (messageToResend?.files ?? []).map((file) => [
          file.user_file_id ?? file.id,
          file,
        ])
      );
      const effectiveFileDescriptors = currentMessageFiles.map(
        (file) =>
          originalFiles.get(file.id) ?? projectsFileToFileDescriptor(file)
      );

      if (!isNewSession) updateChatStateAction(frozenSessionId, "loading");

      const currMessageHistory =
        messageToResendIndex !== null
          ? currentHistory.slice(0, messageToResendIndex)
          : currentHistory;

      // Sending into an unresolved multi-model turn must not block: assume a
      // preference, persist it, and continue the chain from it. An explicit
      // pick already set preferredResponseId, making this a no-op.
      let implicitPreference: {
        message: Message;
        persist: Promise<Response | null>;
        revert: () => void;
      } | null = null;
      if (!regenerationRequest && !messageToResend) {
        const unresolvedTurn = getUnresolvedMultiModelTurn(
          currentHistory,
          currentMessageTreeLocal
        );
        const chosen = unresolvedTurn
          ? chooseImplicitPreferred(
              currentHistory,
              currentMessageTreeLocal,
              unresolvedTurn,
              getMostVisibleResponseId(unresolvedTurn.userMessage.nodeId)
            )
          : null;
        if (
          unresolvedTurn &&
          chosen?.messageId != null &&
          unresolvedTurn.userMessage.messageId != null
        ) {
          // Mirror into the local tree so the panel marks the selection and
          // the chain walk below continues through the chosen response. A
          // failed PUT must undo the mirror, or the turn reads resolved
          // locally, retries skip the PUT, and the send's parent stays off
          // the backend mainline until a reload.
          const originalUserMessage = unresolvedTurn.userMessage;
          implicitPreference = {
            message: chosen,
            persist: setPreferredResponse(
              unresolvedTurn.userMessage.messageId,
              chosen.messageId
            ).catch(() => null),
            revert: () => {
              // A newer explicit pick may have replaced the assumption while
              // the PUT was in flight. Never clobber it with this snapshot.
              const live = useChatSessionStore
                .getState()
                .sessions.get(frozenSessionId)
                ?.messageTree?.get(originalUserMessage.nodeId);
              if (live && live.preferredResponseId !== chosen.messageId) {
                return;
              }
              // Clear only the preference so the retry re-runs the PUT. The
              // chain tip stays on the assumed response.
              const reverted = applyPreferredResponse(
                currentMessageTreeLocal,
                originalUserMessage.nodeId,
                null
              );
              if (!reverted) return;
              currentMessageTreeLocal = reverted;
              updateSessionMessageTree(
                frozenSessionId,
                currentMessageTreeLocal
              );
            },
          };
          currentMessageTreeLocal =
            applyPreferredResponse(
              currentMessageTreeLocal,
              originalUserMessage.nodeId,
              chosen
            ) ?? currentMessageTreeLocal;
        }
      }

      // A failed turn the server saved stays in the conversation, so the next
      // message continues after it. A turn the server rejected before saving
      // has no row to continue from.
      let parentMessage =
        messageToResendParent ||
        implicitPreference?.message ||
        currMessageHistory.findLast(
          (message) => message.messageId !== undefined
        ) ||
        (currentMessageTreeLocal.size === 1
          ? Array.from(currentMessageTreeLocal.values())[0]
          : null);

      // Add user message immediately to the message tree so that the chat
      // immediately reflects the user message
      let initialUserNode: Message;
      let initialAgentNode: Message;
      let initialAssistantNodes: Message[] = [];

      if (regenerationRequest) {
        // For regeneration: keep the existing user message, only create new agent
        initialUserNode = regenerationRequest.parentMessage;
        initialAgentNode = buildEmptyMessage({
          messageType: "assistant",
          parentNodeId: initialUserNode.nodeId,
          nodeIdOffset: 1,
        });
      } else {
        const parentNodeIdForMessage = messageToResend
          ? messageToResend.parentNodeId || SYSTEM_NODE_ID
          : parentMessage?.nodeId || SYSTEM_NODE_ID;
        const result = buildImmediateMessages(
          parentNodeIdForMessage,
          currMessage,
          effectiveFileDescriptors,
          messageToResend
        );
        // The chips show at once; the server's record replaces them.
        initialUserNode = {
          ...result.initialUserNode,
          mentions: sentMentions,
        };
        initialAgentNode = result.initialAgentNode;

        // In multi-model mode, create N assistant placeholder nodes (one per model).
        // Mark the nodes immediately so ChatUI shows the panels from the first
        // render (before any packets arrive).
        if (isMultiModel && selectedModels) {
          initialAssistantNodes = selectedModels.map((model, i) => {
            const node = buildEmptyMessage({
              messageType: "assistant",
              parentNodeId: initialUserNode.nodeId,
              nodeIdOffset: i + 1,
            });
            node.modelDisplayName = model.displayName;
            node.overridden_model = model.modelName;
            node.isMultiModelResponse = true;
            node.is_generating = true;
            return node;
          });
        }
      }

      let messagesToUpsert: Message[];
      if (regenerationRequest) {
        messagesToUpsert = [initialAgentNode];
      } else if (isMultiModel) {
        messagesToUpsert = [initialUserNode, ...initialAssistantNodes];
      } else {
        messagesToUpsert = [initialUserNode, initialAgentNode];
      }
      const historyBeforeSend = currentMessageTreeLocal;
      currentMessageTreeLocal = upsertToCompleteMessageTree({
        messages: messagesToUpsert,
        completeMessageTreeOverride: currentMessageTreeLocal,
        chatSessionId: frozenSessionId,
      });
      if (isNewSession && stillOnComposer()) {
        handleNewSessionNavigation(currChatSessionId);
      }
      if (stillOnComposer() && !messageToResend && !returnTo && !onAccepted)
        resetInputBar();
      // The server saved nothing for this turn: drop its nodes, restore the
      // links of the node they hung from, and give the text back for a retry.
      // Other live changes, such as a preference pick, stay.
      const restoreTreeBeforeSend = () => {
        const store = useChatSessionStore.getState();
        const live =
          store.sessions.get(frozenSessionId)?.messageTree ??
          currentMessageTreeLocal;
        const restored = messageTreeAfterRejectedSend(
          historyBeforeSend,
          live,
          regenerationRequest
            ? initialUserNode.nodeId
            : initialUserNode.parentNodeId
        );
        currentMessageTreeLocal = restored;
        store.updateSessionMessageTree(frozenSessionId, restored);
        if (
          stillOnComposer() &&
          store.currentSessionId === frozenSessionId &&
          !regenerationRequest
        ) {
          restoreSubmittedInput();
        }
      };
      const discardUnsentTurn = () => {
        if (
          controller.signal.reason !== STOP_BEFORE_DISPATCH ||
          useChatSessionStore.getState().sessions.get(frozenSessionId)
            ?.abortController !== controller
        )
          return;
        restoreTreeBeforeSend();
      };
      controller.signal.addEventListener("abort", discardUnsentTurn, {
        once: true,
      });

      let answer = "";

      const stopReason: StreamStopReason | null = null;
      let query: string | null = null;
      let retrievalType: RetrievalType = RetrievalType.None;
      let documents: OnyxDocument[] = [];
      let citations: CitationMap = {};
      let aiMessageImages: FileDescriptor[] | null = null;
      let error: string | null = null;
      let stackTrace: string | null = null;
      let errorCode: string | null = null;
      let isRetryable: boolean = true;
      let errorDetails: Record<string, any> | null = null;

      let finalMessage: BackendMessage | null = null;
      let toolCall: ToolCallMetadata | null = null;
      let files = effectiveFileDescriptors;
      let packets: Packet[] = [];
      let packetsVersion = 0;

      let newUserMessageId: number | null = null;
      let serverNamedChat = false;
      let newAgentMessageId: number | null = null;
      let recordedMentions = initialUserNode.mentions;

      const numModels = selectedModels?.length ?? 0;
      const assistantMessageIds: (number | null)[] = isMultiModel
        ? Array(numModels).fill(null)
        : [];
      const packetsPerModel: Packet[][] = isMultiModel
        ? Array.from({ length: numModels }, () => [])
        : [];
      const documentsPerModel: OnyxDocument[][] = isMultiModel
        ? Array.from({ length: numModels }, () => [])
        : [];
      const citationsPerModel: CitationMap[] = isMultiModel
        ? Array.from({ length: numModels }, () => ({}))
        : [];
      // Track which models have errored so the bottom-of-loop upsert skips them
      const erroredModelIndices = new Set<number>();
      let modelDisplayNames: string[] = isMultiModel
        ? (selectedModels?.map((m) => m.displayName) ?? [])
        : [];

      // rAF-batched flush state. One Zustand write per frame instead of
      // one per packet.
      const dirtyModelIndices = new Set<number>();
      let singleModelDirty = false;
      let userNodeDirty = false;
      let pendingFlush = false;

      /** Build a non-errored multi-model assistant node for upsert. */
      function buildAssistantNodeUpdate(
        idx: number,
        overrides?: Partial<Message>
      ): Message {
        return {
          ...initialAssistantNodes[idx]!,
          messageId: assistantMessageIds[idx] ?? undefined,
          message: "",
          type: "assistant" as const,
          retrievalType,
          query,
          documents: documentsPerModel[idx] || [],
          citations: citationsPerModel[idx] || {},
          files: [] as FileDescriptor[],
          toolCall: null,
          stackTrace: null,
          overridden_model: selectedModels?.[idx]?.modelName,
          modelDisplayName:
            modelDisplayNames[idx] ||
            selectedModels?.[idx]?.displayName ||
            null,
          stopReason,
          packets: packetsPerModel[idx] || [],
          packetCount: packetsPerModel[idx]?.length || 0,
          ...overrides,
        };
      }

      /** With `onlyDirty`, rebuilds only those model nodes — unchanged
       *  siblings keep their stable Message ref so React memo short-circuits. */
      function buildNonErroredNodes(
        overrides?: Partial<Message>,
        onlyDirty?: Set<number> | null
      ): Message[] {
        const nodes: Message[] = [];
        for (let idx = 0; idx < initialAssistantNodes.length; idx++) {
          if (erroredModelIndices.has(idx)) continue;
          if (onlyDirty && !onlyDirty.has(idx)) continue;
          nodes.push(buildAssistantNodeUpdate(idx, overrides));
        }
        return nodes;
      }

      function ownsStream(): boolean {
        const session = useChatSessionStore
          .getState()
          .sessions.get(frozenSessionId);
        return (
          session?.abortController === controller &&
          session.chatState !== "input"
        );
      }

      /** Flush accumulated packet state into the tree as one Zustand
       *  update. No-op when nothing is pending. */
      function flushPendingUpdates() {
        if (!pendingFlush || !ownsStream()) return;
        pendingFlush = false;

        parentMessage =
          parentMessage || currentMessageTreeLocal!.get(SYSTEM_NODE_ID)!;

        let messagesToUpsert: Message[];

        if (isMultiModel) {
          if (dirtyModelIndices.size === 0 && !userNodeDirty) return;

          const dirtySnapshot = new Set(dirtyModelIndices);
          dirtyModelIndices.clear();
          const dirtyNodes = buildNonErroredNodes(undefined, dirtySnapshot);

          if (userNodeDirty) {
            userNodeDirty = false;
            // Read current user node to preserve childrenNodeIds
            // (initialUserNode's are stale from creation time).
            const currentUserNode =
              currentMessageTreeLocal.get(initialUserNode.nodeId) ||
              initialUserNode;
            const updatedUserNode: Message = {
              ...currentUserNode,
              messageId: newUserMessageId ?? undefined,
              files: files,
              mentions: recordedMentions,
            };
            messagesToUpsert = [updatedUserNode, ...dirtyNodes];
          } else {
            messagesToUpsert = dirtyNodes;
          }

          if (messagesToUpsert.length === 0) return;
        } else {
          if (!singleModelDirty) return;
          singleModelDirty = false;

          messagesToUpsert = [
            {
              ...initialUserNode,
              messageId: newUserMessageId ?? undefined,
              files: files,
              mentions: recordedMentions,
            },
            {
              ...initialAgentNode,
              messageId: newAgentMessageId ?? undefined,
              message: answer,
              errorMessage: error,
              errorCode,
              isRetryable,
              errorDetails,
              type: error ? "error" : "assistant",
              retrievalType,
              query: finalMessage?.rephrased_query || query,
              documents: documents,
              citations: finalMessage?.citations || citations || {},
              files: finalMessage?.files || aiMessageImages || [],
              toolCall: finalMessage?.tool_call || toolCall,
              stackTrace: stackTrace,
              overridden_model: finalMessage?.overridden_model,
              stopReason: stopReason,
              packets: packets,
              packetCount: packets.length,
              processingDurationSeconds:
                finalMessage?.processing_duration_seconds ??
                (() => {
                  const startTime = useChatSessionStore
                    .getState()
                    .getStreamingStartTime(frozenSessionId);
                  return startTime
                    ? Math.floor((Date.now() - startTime) / 1000)
                    : undefined;
                })(),
            },
          ];
        }

        writeAnswers(messagesToUpsert);
      }

      /** Merges the send's updates into the chat's current tree. An answer
       *  that a newer stream writes, such as its continuation, keeps its
       *  rows, and rows that others added stay. */
      function writeAnswers(messages: Message[]) {
        const streamId = claimedStream?.stream_id ?? null;
        currentMessageTreeLocal = upsertToCompleteMessageTree({
          messages: messages.filter(
            (message) =>
              message.type === "user" ||
              writesAnswer(streamId, message.messageId)
          ),
          completeMessageTreeOverride:
            useChatSessionStore.getState().sessions.get(frozenSessionId)
              ?.messageTree ?? currentMessageTreeLocal,
          chatSessionId: frozenSessionId,
        });
      }

      /** Awaits next animation frame (or a setTimeout fallback when the
       *  tab is hidden — rAF is paused in background tabs, which would
       *  otherwise hang the stream loop here), then flushes. Aligns
       *  React updates with the paint cycle when visible. */
      function flushViaRAF(): Promise<void> {
        return new Promise<void>((resolve) => {
          let done = false;
          const flush = () => {
            if (done) return;
            done = true;
            flushPendingUpdates();
            resolve();
          };
          requestAnimationFrame(flush);
          setTimeout(flush, 100);
        });
      }

      let streamSucceeded = false;
      let saveFailed = false;
      let stack: CurrentMessageFIFO | null = null;
      let rejectedSendError: SessionError | undefined;
      let resolveReaderFinished: (error?: SessionError) => void = () => {};
      const readerFinished = new Promise<SessionError | void>((resolve) => {
        resolveReaderFinished = resolve;
      });
      // The send reads its own stream, so a decision that names it as the
      // continuation does not start a second reader.
      let claimedStream: ChatStream | null = null;
      let readerDone = false;

      try {
        // Selection-time override writes are best-effort. Await confirmation
        // so the backend's session-row read during the send sees the current
        // selections. A failed write surfaces as a chat error and the next
        // send re-persists.
        if (isLive) await llmManager.persistOverrides(currChatSessionId);
        if (controller.signal.aborted || !ownsStream()) return;

        // The send's mainline walk must see the assumed preference. An
        // unconfirmed write can 400 with "not on the latest mainline".
        if (implicitPreference) {
          const res = await implicitPreference.persist;
          if (controller.signal.aborted || !ownsStream()) return;
          if (!res?.ok) {
            implicitPreference.revert();
            const data = res ? await res.json().catch(() => ({})) : {};
            throw new Error(
              data.detail ?? "Failed to set the preferred response"
            );
          }
        }

        const effectivePreference = effectiveChatPreference({
          requestedToolId: toolConfiguration.preferredToolId,
          requestedAction: toolConfiguration.preferredAction,
          agent: activeAgent,
          isIntegrationEnabled: toolConfiguration.isIntegrationEnabled,
        });

        // The sandbox proxy reads the saved options, so the turn waits for the
        // user's latest pick to be saved.
        if (isLive) await flushToolOptions(currChatSessionId);
        if (controller.signal.aborted || !ownsStream()) return;
        if (inSidePanel && sentChromeContext === null)
          sentChromeContext = getChromeContext();
        // A choice that the chat's switch lacks goes with this message.
        const browserChoice = isLive
          ? (newChatBrowser ?? unsavedChrome(currChatSessionId))
          : null;
        stack = new CurrentMessageFIFO();
        useChatSessionStore.getState().updateSessionData(frozenSessionId, {
          sendAcknowledged: stack.acknowledged,
          readerFinished,
        });
        stack.acknowledged.then(
          (stream) => {
            // The server saved the turn, and the choice with it.
            if (stream && browserChoice !== null)
              dropUnsavedChrome(currChatSessionId, browserChoice);
            if (stream && !readerDone && claimStreamReader(stream))
              claimedStream = stream;
          },
          () => {}
        );
        const singleModel = noModel ? undefined : finalLLM;
        updateCurrentMessageFIFO(stack, {
          signal: controller.signal,
          message: currMessage,
          fileDescriptors: effectiveFileDescriptors,
          mentions: sentMentions,
          parentMessageId: (() => {
            const parentId =
              regenerationRequest?.parentMessage.messageId ??
              parentMessage?.messageId ??
              null;
            // Don't send SYSTEM_MESSAGE_ID (-3) as parent, use null instead
            // The backend expects null for "the first message in the chat"
            return parentId === SYSTEM_MESSAGE_ID ? null : parentId;
          })(),
          chatSessionId: currChatSessionId,
          ...(isLive
            ? {
                // Tool choices are made for one agent. Another agent answers
                // with its own defaults, or it would lose tools and get
                // foreign filters.
                toolOptions: {
                  allowed: ownToolChoices ? toolConfiguration.allowed : null,
                  preferred: ownToolChoices ? effectivePreference : null,
                  internal_search_filters: ownToolChoices
                    ? searchFilters
                    : null,
                  approval_mode: toolConfiguration.approvalMode,
                },
                modelProvider: singleModel?.name || undefined,
                modelVersion: singleModel
                  ? singleModel.modelName ||
                    searchParams?.get(SEARCH_PARAM_NAMES.MODEL_VERSION) ||
                    undefined
                  : undefined,
                modelConfigurationId:
                  singleModel?.modelConfigurationId ?? undefined,
                // Only a chosen temperature is sent, zero included. Without one the
                // backend resolves the admin default, then GEN_AI_TEMPERATURE.
                temperature: llmManager.hasTemperatureOverride
                  ? llmManager.temperature
                  : undefined,
                origin: extension?.isExtension ? "chrome_extension" : "webapp",
                additionalContext,
                chromeContext: sentChromeContext,
                browser: browserChoice,
                llmOverrides: isMultiModel
                  ? selectedModels!.map((m) => ({
                      model_provider: m.name,
                      model_version: m.modelName,
                      display_name: m.displayName,
                      model_configuration_id:
                        m.modelConfigurationId ?? undefined,
                    }))
                  : undefined,
              }
            : MOCK_CHAT_OPTIONS),
        });

        const delay = (ms: number) => {
          return new Promise((resolve) => setTimeout(resolve, ms));
        };

        await delay(50);
        while (!stack.isComplete || !stack.isEmpty()) {
          if (stack.isEmpty()) {
            if (pendingFlush) {
              await flushViaRAF();
            } else {
              await delay(0.5);
            }
          }

          if (!ownsStream() || controller.signal.aborted) {
            controller.abort();
            return;
          }
          if (!stack.isEmpty()) {
            const packet = stack.nextPacket();
            if (!packet) {
              continue;
            }

            if (
              useChatSessionStore.getState().sessions.get(frozenSessionId)
                ?.chatState !== "cancelling"
            ) {
              updateChatStateAction(frozenSessionId, "streaming");
            }
            // Only set start time once (guard prevents reset on each packet)
            // Use getState() to avoid stale closure - sessions captured at render time becomes stale in async loop
            if (
              !useChatSessionStore.getState().sessions.get(frozenSessionId)
                ?.streamingStartTime
            ) {
              setStreamingStartTime(frozenSessionId, Date.now());
            }

            if (Object.hasOwn(packet, "chat_session_name")) {
              // The turn's stream only carries the name of its own chat.
              serverNamedChat = true;
              void refreshChatSessions();
              void fetchProjects();
              continue;
            }

            if ((packet as MessageResponseIDInfo).user_message_id) {
              // The server saved the follow-up, which moves its chat to the
              // top of the sidebar. A new chat refreshes on navigation.
              if (!isNewSession && newUserMessageId === null) {
                void refreshChatSessions();
              }
              newUserMessageId = (packet as MessageResponseIDInfo)
                .user_message_id;
              // SAFETY: only ID info lines carry user_message_id.
              recordedMentions =
                (packet as MessageResponseIDInfo).mentions ?? recordedMentions;
              userNodeDirty = true;

              if (extension?.isExtension) {
                track(AnalyticsEvent.EXTENSION_CHAT_QUERY, {
                  extension_context: extension.context,
                  assistant_id: activeAgent?.id,
                  has_files: effectiveFileDescriptors.length > 0,
                });
              }
            }

            if (
              (packet as MessageResponseIDInfo).reserved_assistant_message_id
            ) {
              newAgentMessageId = (packet as MessageResponseIDInfo)
                .reserved_assistant_message_id;
            }

            // Multi-model: handle reserved IDs for N parallel model responses.
            // This packet is metadata-only — skip the content-processing chain below.
            if (
              isMultiModel &&
              Object.hasOwn(packet, "responses") &&
              Array.isArray(
                (packet as MultiModelMessageResponseIDInfo).responses
              )
            ) {
              const multiPacket = packet as MultiModelMessageResponseIDInfo;
              newUserMessageId =
                multiPacket.user_message_id ?? newUserMessageId;
              for (let mi = 0; mi < multiPacket.responses.length; mi++) {
                const slot = multiPacket.responses[mi]!;
                assistantMessageIds[mi] = slot.message_id;
                if (slot.model_name) {
                  modelDisplayNames[mi] = slot.model_name;
                }
              }
              userNodeDirty = true;
              pendingFlush = true;
              continue;
            }

            if (Object.hasOwn(packet, "user_files")) {
              const userFiles = (packet as UserKnowledgeFilePacket).user_files;
              // Ensure files are unique by id
              const newUserFiles = userFiles.filter(
                (newFile) =>
                  !files.some((existingFile) => existingFile.id === newFile.id)
              );
              files = files.concat(newUserFiles);
              if (newUserFiles.length > 0) userNodeDirty = true;
            }

            if (Object.hasOwn(packet, "file_ids")) {
              aiMessageImages = (packet as FileChatDisplay).file_ids.map(
                (fileId) => {
                  return {
                    id: fileId,
                    type: ChatFileType.IMAGE,
                  };
                }
              );
            } else if (
              Object.hasOwn(packet, "error") &&
              (packet as any).error != null
            ) {
              const streamingError = packet as StreamingError;
              saveFailed ||=
                streamingError.error_code === "RESPONSE_SAVE_ERROR";

              // In multi-model mode, route per-model errors to the specific model's
              // node instead of killing the entire stream. Other models keep streaming.
              if (isMultiModel) {
                // Multi-model: isolate the error to its panel. Never throw
                // or set global error state — other models keep streaming.
                const errorModelIndex = streamingError.details?.model_index as
                  | number
                  | undefined;
                if (
                  errorModelIndex != null &&
                  errorModelIndex >= 0 &&
                  errorModelIndex < initialAssistantNodes.length
                ) {
                  const failedPackets = packetsPerModel[errorModelIndex]!;
                  failedPackets.push({
                    placement: {
                      turn_index: 0,
                      tab_index: 0,
                      model_index: errorModelIndex,
                    },
                    obj: { type: "stop" },
                  });
                  erroredModelIndices.add(errorModelIndex);
                  dirtyModelIndices.delete(errorModelIndex);
                  writeAnswers([
                    {
                      ...buildAssistantNodeUpdate(errorModelIndex),
                      errorMessage: streamingError.error,
                      type: "error",
                      stackTrace: streamingError.stack_trace || null,
                      errorCode: streamingError.error_code || null,
                      isRetryable: streamingError.is_retryable ?? true,
                      errorDetails: streamingError.details || null,
                      is_generating: false,
                    },
                  ]);
                } else {
                  // Error without model_index in multi-model — can't route
                  // to a specific panel. Log and continue; the stream loop
                  // stays alive for other models.
                  console.warn(
                    "Multi-model error without model_index:",
                    streamingError.error
                  );
                }
                continue;
              } else {
                error = streamingError.error;
                stackTrace = streamingError.stack_trace || null;
                errorCode = streamingError.error_code || null;
                isRetryable = streamingError.is_retryable ?? true;
                errorDetails = streamingError.details || null;

                updateSubmittedMessage(frozenSessionId, "");

                throw new Error(streamingError.error);
              }
            } else if (Object.hasOwn(packet, "message_id")) {
              finalMessage = packet as BackendMessage;
            } else if (Object.hasOwn(packet, "stop_reason")) {
              const stop_reason = (packet as StreamStopInfo).stop_reason;
              if (stop_reason === StreamStopReason.CONTEXT_LENGTH) {
                updateCanContinue(true, frozenSessionId);
              }
            } else if (Object.hasOwn(packet, "obj")) {
              const typedPacket = packet as Packet;
              const packetObj = typedPacket.obj;

              // The agent opens a page: the live chat shows its Browser tab
              if (isBrowserOpenStart(packetObj))
                void openAgentBrowser(frozenSessionId);

              if (isMultiModel) {
                const modelIndex = packetRecipient(
                  typedPacket,
                  packetsPerModel.length
                );
                if (modelIndex === "all") {
                  for (let mi = 0; mi < packetsPerModel.length; mi++) {
                    packetsPerModel[mi]!.push(typedPacket);
                    if (!erroredModelIndices.has(mi)) {
                      dirtyModelIndices.add(mi);
                    }
                  }
                } else if (modelIndex !== null) {
                  packetsPerModel[modelIndex]!.push(typedPacket);
                  if (!erroredModelIndices.has(modelIndex)) {
                    dirtyModelIndices.add(modelIndex);
                  }

                  if (packetObj.type === "citation_info") {
                    const citationInfo = packetObj as {
                      type: "citation_info";
                      citation_number: number;
                      document_id: string;
                    };
                    citationsPerModel[modelIndex] = {
                      ...citationsPerModel[modelIndex],
                      [citationInfo.citation_number]: citationInfo.document_id,
                    };
                  } else if (packetObj.type === "message_start") {
                    const messageStart = packetObj as MessageStart;
                    if (messageStart.final_documents) {
                      documentsPerModel[modelIndex] =
                        messageStart.final_documents;
                      if (modelIndex === 0 && initialAssistantNodes[0]) {
                        updateSelectedNodeForDocDisplay(
                          frozenSessionId,
                          initialAssistantNodes[0].nodeId
                        );
                      }
                    }
                  }
                }
              } else {
                packets.push(typedPacket);
                packetsVersion++;
                singleModelDirty = true;

                if (packetObj.type === "citation_info") {
                  const citationInfo = packetObj as {
                    type: "citation_info";
                    citation_number: number;
                    document_id: string;
                  };
                  citations = {
                    ...citations,
                    [citationInfo.citation_number]: citationInfo.document_id,
                  };
                } else if (packetObj.type === "message_start") {
                  const messageStart = packetObj as MessageStart;
                  if (messageStart.final_documents) {
                    documents = messageStart.final_documents;
                    updateSelectedNodeForDocDisplay(
                      frozenSessionId,
                      initialAgentNode.nodeId
                    );
                  }
                }
              }
            } else if (
              !Object.hasOwn(packet, "user_message_id") &&
              !Object.hasOwn(packet, "reserved_assistant_message_id")
            ) {
              console.warn("Unknown packet:", JSON.stringify(packet));
            }

            if (!isMultiModel) singleModelDirty = true;
            pendingFlush = true;
          }
        }
        if (!ownsStream()) {
          controller.abort();
          return;
        }
        // Flush any tail state from the final packet(s) before declaring
        // the stream complete. Without this, the last ≤1 frame of packets
        // could get stranded in local state.
        flushPendingUpdates();

        if (stack.approvalPending) {
          restoreTreeBeforeSend();
          showPendingRequest();
        } else {
          // Surface FIFO errors (e.g. 429 before any packets arrive) so the
          // catch block replaces the thinking placeholder with an error message.
          if (stack.error) {
            throw new Error(
              stack.agentRejection
                ? tHandoff(stack.agentRejection)
                : stack.error
            );
          }
          streamSucceeded = true;
        }
      } catch (e: any) {
        if (controller.signal.aborted || !ownsStream()) return;
        console.log("Error:", e);
        const errorMsg = e.message;
        // Null: the server answered without admitting the turn.
        const admission = stack
          ? await stack.acknowledged.catch(() => undefined)
          : null;
        if (controller.signal.aborted || !ownsStream()) return;
        if (admission === null) {
          restoreTreeBeforeSend();
          rejectedSendError = {
            error: errorMsg,
            errorCode: errorCode ?? undefined,
            isRetryable,
            details: errorDetails ?? undefined,
            stackTrace,
          };
        } else {
          // Without a server error, the server can still run the turn.
          const lostOutputs = new Set<Packet[]>();
          for (const output of isMultiModel
            ? packetsPerModel.filter(
                (_, index) => !erroredModelIndices.has(index)
              )
            : [packets]) {
            if (!output.some((packet) => packet.obj.type === "stop")) {
              output.push({
                placement: { turn_index: 0, tab_index: 0 },
                obj: { type: "stop" },
              });
              if (error === null) lostOutputs.add(output);
            }
          }
          // Keep the live question node: a regenerated question keeps its
          // other answers, and a new one gets its saved ID.
          const liveUserNode =
            currentMessageTreeLocal.get(initialUserNode.nodeId) ??
            initialUserNode;
          const userErrorNode: Message = {
            ...liveUserNode,
            messageId: newUserMessageId ?? liveUserNode.messageId,
            mentions: recordedMentions,
          };

          const errorAssistantNodes: Message[] = isMultiModel
            ? buildNonErroredNodes({
                errorMessage: errorMsg,
                type: "error" as const,
                stackTrace,
                errorCode,
                isRetryable,
                errorDetails,
                is_generating: false,
              }).map((node) => ({
                ...node,
                streamLost: lostOutputs.has(node.packets),
              }))
            : [
                {
                  ...(currentMessageTreeLocal.get(initialAgentNode.nodeId) ??
                    initialAgentNode),
                  messageId: newAgentMessageId ?? undefined,
                  message: answer,
                  errorMessage: errorMsg,
                  type: "error" as const,
                  files: aiMessageImages || [],
                  documents,
                  citations,
                  toolCall,
                  parentNodeId: initialUserNode.nodeId,
                  is_generating: false,
                  packets,
                  packetCount: packets.length,
                  streamLost: lostOutputs.has(packets),
                  stackTrace: stackTrace,
                  errorCode: errorCode,
                  isRetryable: isRetryable,
                  errorDetails: errorDetails,
                },
              ];

          writeAnswers([userErrorNode, ...errorAssistantNodes]);
        }
      } finally {
        try {
          // Finish every successful panel before Stop can release the input.
          if (
            isMultiModel &&
            initialAssistantNodes.length > 0 &&
            streamSucceeded
          ) {
            writeAnswers(buildNonErroredNodes({ is_generating: false }));
          }
        } finally {
          controller.signal.removeEventListener("abort", discardUnsentTurn);
          readerDone = true;
          if (claimedStream !== null) releaseStreamReader(claimedStream);
          resolveReaderFinished(rejectedSendError);
        }
      }

      const wasCancelling =
        useChatSessionStore.getState().sessions.get(frozenSessionId)
          ?.chatState === "cancelling";
      await settleChatSession({
        sessionId: frozenSessionId,
        controller,
        errorMessage: tReadiness("checkFailed"),
        refreshHistory: !streamSucceeded || saveFailed || wasCancelling,
        preparationError: stack === null ? rejectedSendError : undefined,
      });

      // The server names a new chat while it answers. If its name did not
      // arrive on the stream, ask for it; the server returns a saved name
      // rather than generating another.
      if (shouldAutoNameChatSessionAfterResponse && !serverNamedChat) {
        handleNewSessionNaming(currChatSessionId);
      }
    },
    [
      // Narrow to stable fields from managers to avoid re-creation
      searchFilters,
      llmManager.currentLlm,
      llmManager.temperature,
      llmManager.hasTemperatureOverride,
      llmManager.persistOverrides,
      activeAgent,
      sessionAgent,
      availableAgents,
      existingChatSessionId,
      incognitoSessionId,
      searchParams,
      resetInputBar,
      restoreInputBar,
      showPendingRequest,
      t,
      tDev,
      updateSelectedNodeForDocDisplay,
      currentMessageTree,
      tReadiness,
      // Ensure the configuration the chat was given is what gets sent
      toolConfiguration,
      // Keep tool preference-derived values fresh
      fetchProjects,
      pinnedAgents,
      togglePinnedAgent,
    ]
  );

  const handleMessageSpecificFileUpload = useCallback(
    async (acceptedFiles: File[]) => {
      const target = chatSendTarget(
        existingChatSessionId,
        useChatSessionStore.getState().currentSessionId
      );
      if (target !== "live") {
        if (target === "mock") toast.error(tDev("textOnly"));
        return;
      }
      const [_, llmModel] = getFinalLLM(
        llmManager.llmProviders || [],
        activeAgent || null,
        llmManager.currentLlm
      );
      const llmAcceptsImages = modelSupportsImageInput(
        llmManager.llmProviders || [],
        llmModel
      );

      const imageFiles = acceptedFiles.filter((file) =>
        file.type.startsWith("image/")
      );

      if (imageFiles.length > 0 && !llmAcceptsImages) {
        toast.error(
          "The current model does not support image input. Please select a model with Vision support."
        );
        return;
      }
      const uploadSessionId = getCurrentSessionId();
      const managesChatState =
        (useChatSessionStore.getState().sessions.get(uploadSessionId)
          ?.chatState ?? "input") === "input";
      if (managesChatState) updateChatStateAction(uploadSessionId, "uploading");
      const uploadedMessageFiles = await beginUpload(
        Array.from(acceptedFiles),
        null
      );
      setCurrentMessageFiles((prev) => [...prev, ...uploadedMessageFiles]);
      if (
        managesChatState &&
        useChatSessionStore.getState().sessions.get(uploadSessionId)
          ?.chatState === "uploading"
      ) {
        updateChatStateAction(uploadSessionId, "input");
      }
    },
    [activeAgent, beginUpload, existingChatSessionId, llmManager, tDev]
  );

  useEffect(() => {
    return () => {
      // Cleanup which only runs when the component unmounts (i.e. when you navigate away).
      const currentSession = getCurrentSessionId();
      const abortController = sessions.get(currentSession)?.abortController;
      if (abortController) {
        abortController.abort();
      }
    };
  }, [pathname]);

  useEffect(() => {
    const handleSlackChatRedirect = async () => {
      const slackChatId = searchParams.get("slackChatId");
      if (!slackChatId) return;

      // Set isReady to false before starting retrieval to display loading text
      const currentSessionId = getCurrentSessionId();
      if (currentSessionId) {
        setIsReady(currentSessionId, false);
      }

      try {
        const response = await fetch("/api/chat/seed-chat-session-from-slack", {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
          },
          body: JSON.stringify({
            chat_session_id: slackChatId,
          }),
        });

        if (!response.ok) {
          throw new Error("Failed to seed chat from Slack");
        }

        const data = await response.json();

        navigation.go(data.redirect_url);
      } catch (error) {
        console.error("Error seeding chat from Slack:", error);
        toast.error("Failed to load chat from Slack");
      }
    };

    handleSlackChatRedirect();
  }, [searchParams, navigation]);

  // check if there's an image file in the message history so that we know
  // which LLMs are available to use
  const imageFileInMessageHistory = useMemo(() => {
    return currentMessageHistory
      .filter((message) => message.type === "user")
      .some((message) =>
        message.files.some((file) => file.type === ChatFileType.IMAGE)
      );
  }, [currentMessageHistory]);

  useEffect(() => {
    llmManager.updateImageFilesPresent(imageFileInMessageHistory);
  }, [imageFileInMessageHistory]);

  useEffect(() => {
    const currentSessionId = getCurrentSessionId();
    if (currentSessionId) {
      setIsReady(currentSessionId, true);
    }
  }, []);

  return {
    onSubmit,
    stopGenerating,
    handleMessageSpecificFileUpload,
  };
}
