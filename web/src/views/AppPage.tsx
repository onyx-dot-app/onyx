"use client";

import {
  redirect,
  useNavigation,
  usePathname,
  useSearchParams,
} from "@opal/navigation";
import { SourceMetadata, ValidSources } from "@/lib/connectors/types/source";
import { loginPath } from "@/lib/auth/paths";
import { endIncognitoSession } from "@/app/app/services/lib";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { SEARCH_PARAM_NAMES } from "@/app/app/services/searchParams";
import { useLlmManager } from "@/lib/hooks";
import { useFederatedConnectors } from "@/lib/connectors/hooks";
import {
  useJumpToLatestReason,
  useOpenArtifactFromUrl,
  useSendChatMessageFromURL,
} from "@/lib/chat/hooks";
import { MinimalOnyxDocument } from "@/lib/search/types";
import { useToolConfiguration } from "@/lib/tools/hooks";
import { useSettings } from "@/lib/settings/hooks";
import Dropzone from "react-dropzone";
import { useAppBackground } from "@/providers/AppBackgroundProvider";
import AppInputBar, {
  type AppInputBarHandle,
  type ComposerSubmission,
} from "@/sections/input/AppInputBar";
import { FileDropOverlay } from "@/sections/input/FileDropOverlay";
import useChatSessions from "@/hooks/useChatSessions";
import useCCPairs from "@/hooks/useCCPairs";
import { useDocumentSets } from "@/lib/hooks/useDocumentSets";
import { useAgents } from "@/lib/agents/hooks";
import { AppPopup } from "@/app/app/components/AppPopup";
import { useUser } from "@/providers/UserProvider";
import { useCurrentUser } from "@/lib/users/hooks";
import { NoAgentModal } from "@/lib/agents/components";
import PreviewModal from "@/sections/modals/PreviewModal";
import { useSendMessageToParent } from "@/lib/extension/hooks";
import { FederatedConnectorDetail } from "@/lib/types";
import { SourcesPanel } from "@/sections/chat/SourcesPanel";
import {
  CHAT_FILES_PANEL,
  CurrentChatRightPanel,
} from "@/sections/chat/ChatRightPanel";
import { PublishedFilesPanelContext } from "@/sections/chat/PublishedFileCards";
import useChatController from "@/hooks/useChatController";
import useMultiModelChat from "@/hooks/useMultiModelChat";
import MultiModelSelector from "@/sections/model-selector/MultiModelSelector";
import { useActiveAgent } from "@/lib/agents/hooks";
import useChatSessionController from "@/hooks/useChatSessionController";
import useDeepResearchToggle from "@/hooks/useDeepResearchToggle";
import { useIncognito } from "@/providers/IncognitoProvider";
import { isAssistant } from "@/lib/agents/utils";
import AgentDescription from "@/app/app/components/AgentDescription";
import {
  useChatSessionStore,
  useCurrentMessageHistory,
  useCurrentMessageTree,
} from "@/app/app/stores/useChatSessionStore";
import {
  useCurrentChatState,
  useIsReady,
  useIsFetchingChatMessages,
  useSourcesShown,
  useCurrentIsStreamDraining,
  useRightPanelShown,
  useSelectedNodeForDocDisplay,
} from "@/app/app/stores/useChatSessionStore";
import FederatedOAuthModal from "@/components/chat/FederatedOAuthModal";
import { messageRowId } from "@/lib/chat/rowIds";
import { useScrollToNewTurn } from "@/lib/chatScroll/hooks";
import ChatScrollContainer, {
  ChatScrollContainerHandle,
} from "@/lib/chatScroll/components/ChatScrollContainer";
import ChatFind from "@/sections/chat/ChatFind";
import { SubagentBar, SubagentView } from "@/sections/chat/SubagentView";
import {
  ProjectContextPanel,
  ProjectChatSessionList,
} from "@/lib/projects/components";
import { useProjectsContext } from "@/lib/projects/providers";
import type {
  ComposedMessage,
  MessageEdit,
  UnsentMessage,
} from "@/lib/chat/types";
import { useActiveProject, useProjects } from "@/lib/projects/hooks";
import { getProjectTokenCount } from "@/lib/projects/svc";
import { cn } from "@opal/utils";
import Suggestions from "@/sections/Suggestions";
import { DEFAULT_AGENT_ID } from "@/lib/constants";
import { useSuggestedQuestions } from "@/lib/suggestedQuestions/hooks";
import { isFilePending, resendFiles } from "@/lib/projects/utils";
import { OnboardingFlow } from "@/lib/onboarding/components";
import {
  useOnboardingInputLock,
  useOnboardingLayout,
  useShowOnboarding,
} from "@/lib/onboarding/hooks";
import { SvgChevronDown } from "@opal/icons";
import { Button, Presence, ShadowDiv, Spacer } from "@opal/components";
import { ChatInputLoader, PageLoader } from "@opal/loaders";
import ChatHistoryLoader from "@/sections/chat/ChatHistoryLoader";
import {
  IllustrationContent,
  RootLayout,
  toast,
  useToastFromQuery,
  Section,
} from "@opal/layouts";
import { SvgNotFound, SvgNoAccess } from "@opal/illustrations";
import { useChatSessionSupportsRetrieval } from "@/lib/app/hooks";
import { useAppPosition } from "@/lib/navigation/hooks";
import useScreenSize from "@/hooks/useScreenSize";
import { useSidebarState } from "@opal/layouts";
import { usePublishedHeight } from "@opal/hooks";
import { useQueryController } from "@/providers/QueryControllerProvider";
import WelcomeMessage from "@/app/app/components/WelcomeMessage";
import ChatUI from "@/sections/chat/ChatUI";
import ScheduledRunBanner from "@/sections/scheduledTasks/ScheduledRunBanner";
import { CHAT_WIDTH_TRANSITION } from "@/lib/chat/layout";
import { useWideChat } from "@/providers/WideChatProvider";
import { paidTierGated } from "@/ce";
import EESearchUI from "@/ee/sections/SearchUI";
const SearchUI = paidTierGated(EESearchUI);
import { motion, AnimatePresence } from "motion/react";
import { useTranslations } from "next-intl";
import {
  typeToFocusHandlers,
  type TypeToFocusHandlers,
} from "@/lib/chat/typeToFocus";

interface FadeProps {
  show: boolean;
  children?: React.ReactNode;
  className?: string;
}

function Fade({ show, children, className }: FadeProps) {
  return (
    <AnimatePresence>
      {show && (
        <motion.div
          initial={{ opacity: 0 }}
          animate={{ opacity: 1 }}
          exit={{ opacity: 0 }}
          transition={{ duration: 0.15 }}
          className={className}
        >
          {children}
        </motion.div>
      )}
    </AnimatePresence>
  );
}

export interface ChatPageProps {
  firstMessage?: string;
}

export default function AppPage({ firstMessage }: ChatPageProps) {
  // Performance tracking
  // Keeping this here in case we need to track down slow renders in the future
  // const renderCount = useRef(0);
  // renderCount.current++;
  // const renderStartTime = performance.now();

  // useEffect(() => {
  //   const renderTime = performance.now() - renderStartTime;
  //   if (renderTime > 10) {
  //     console.log(
  //       `[ChatPage] Slow render #${renderCount.current}: ${renderTime.toFixed(
  //         2
  //       )}ms`
  //     );
  //   }
  // });

  const t = useTranslations("chat.app");
  const navigation = useNavigation();
  const appPosition = useAppPosition();
  const { isMobile } = useScreenSize();

  useToastFromQuery({
    oauth_connected: {
      message: t("oauthConnected.toast"),
      type: "success",
    },
  });
  const pathname = usePathname();
  const searchParams = useSearchParams();
  // A subagent of the open chat that the main view shows in its place
  const shownSubagentId = appPosition.isChat()
    ? (searchParams?.get(SEARCH_PARAM_NAMES.SUBAGENT_ID) ?? null)
    : null;

  // Use SWR hooks for data fetching
  const {
    chatSessions,
    refreshChatSessions,
    currentChatSession,
    currentChatSessionId,
    isLoading: isLoadingChatSessions,
  } = useChatSessions();
  const { vectorDbEnabled, disable_default_assistant } = useSettings();

  const {
    currentMessageFiles,
    setCurrentMessageFiles,
    currentProjectId,
    currentProjectDetails,
    lastFailedFiles,
    clearLastFailedFiles,
  } = useProjectsContext();

  const isInitialLoad = useRef(true);

  const { agents, isLoading: isLoadingAgents } = useAgents();

  const { user, userResolution } = useUser();
  // `useUser()` reports null while loading, so gating on it would redirect during
  // the /me load window. Read the raw result instead (undefined = loading, null =
  // resolved signed-out). This matters for anonymous users specifically: they're
  // kept on the login page, so unlike logged-in users they wouldn't bounce back.
  const { user: resolvedUser } = useCurrentUser();

  const activeAgent = useActiveAgent();
  // On the Playground, every chat open asks for the person's suggested
  // questions, whatever the agent, so the server records the visit. Only the
  // default agent shows them.
  const { suggestions } = useSuggestedQuestions(
    appPosition.isNewSession() || appPosition.isAgent()
      ? (activeAgent?.id ?? null)
      : null
  );

  // An explicit agent pick supersedes project context — the two cannot both
  // scope a new chat. This used to ride on the agent-selection callback, but
  // it is a URL concern, so it is stated against the URL.
  useEffect(() => {
    const params = new URLSearchParams(searchParams?.toString() || "");
    if (
      params.has(SEARCH_PARAM_NAMES.AGENT_ID) &&
      params.has(SEARCH_PARAM_NAMES.PROJECT_ID)
    ) {
      params.delete(SEARCH_PARAM_NAMES.PROJECT_ID);
      navigation.go(`?${params.toString()}`, { replace: true, scroll: false });
    }
  }, [searchParams, navigation]);

  const toolConfiguration = useToolConfiguration();

  const { deepResearchEnabled, toggleDeepResearch } = useDeepResearchToggle({
    chatSessionId: currentChatSessionId,
    agentId: activeAgent?.id,
    toolConfiguration,
  });

  // Incognito lives in context so the top-bar toggle and this page stay in
  // sync. This page owns the derived lock, the teardown on leaving a session,
  // and the unload beacon.
  const {
    incognitoEnabled,
    incognitoEnabledRef,
    incognitoSessionId,
    setIncognitoSessionId,
    setIncognitoEnabled,
    setIncognitoLocked,
  } = useIncognito();
  // Resolved from the chat, not the URL: `projectId` is dropped once a chat
  // opens (`PARAMS_TO_SKIP` in `app/app/services/lib.tsx`), so `currentProjectId`
  // is null inside a project chat. This value is what reaches the backend, so
  // reading the search param let a project chat send deep research and error.
  const { isLoading: isLoadingProjects } = useProjects();
  const activeProject = useActiveProject();
  // Withhold until the projects snapshot has loaded: an unloaded list makes a
  // project chat look like a normal one, and this value reaches the backend.
  const deepResearchEnabledForCurrentWorkflow =
    !isLoadingProjects && activeProject === null && deepResearchEnabled;

  const [presentingDocument, setPresentingDocument] =
    useState<MinimalOnyxDocument | null>(null);

  const llmManager = useLlmManager(
    currentChatSession ?? undefined,
    activeAgent
  );

  const {
    showOnboarding,
    onboardingDismissed,
    onboardingState,
    onboardingActions,
    isOnboardingResolved,
    finishOnboarding,
    hideOnboarding,
  } = useShowOnboarding({
    activeAgent,
    isLoadingChatSessions,
    chatSessionsCount: chatSessions.length,
    userId: user?.id,
  });

  // Show toast if any files failed in ProjectsContext reconciliation
  useEffect(() => {
    if (lastFailedFiles && lastFailedFiles.length > 0) {
      const names = lastFailedFiles.map((f) => f.name).join(", ");
      toast.error(
        t("failedFiles.toast", { count: lastFailedFiles.length, names })
      );
      clearLastFailedFiles();
    }
  }, [lastFailedFiles, clearLastFailedFiles, t]);

  const chatInputBarRef = useRef<AppInputBarHandle>(null);
  // Build the handlers at event time, so render never reads the ref.
  const typeToFocus: TypeToFocusHandlers = {
    onKeyDown: (event) => typeToFocusHandlers(chatInputBarRef).onKeyDown(event),
    onPaste: (event) => typeToFocusHandlers(chatInputBarRef).onPaste(event),
  };

  // An unresolved agent reads as plain chat, so a named-agent layout never
  // flashes for an agent that is not there yet.
  const isPlainChat = !activeAgent || isAssistant(activeAgent);

  const scrollContainerRef = useRef<ChatScrollContainerHandle>(null);
  const { hasBackground } = useAppBackground();
  const [showScrollButton, setShowScrollButton] = useState(false);
  const jumpToLatestReason = useJumpToLatestReason(showScrollButton);

  // Reset scroll button when session changes
  useEffect(() => {
    setShowScrollButton(false);
  }, [currentChatSessionId]);

  const handleScrollToBottom = useCallback(() => {
    scrollContainerRef.current?.scrollToBottom();
  }, []);

  const resetInputBar = useCallback(() => {
    chatInputBarRef.current?.reset();
    setCurrentMessageFiles([]);
  }, [setCurrentMessageFiles]);

  const restoreInputBar = useCallback((unsent: UnsentMessage) => {
    chatInputBarRef.current?.restore(unsent);
  }, []);

  const editMessage = useCallback((edit: MessageEdit) => {
    chatInputBarRef.current?.editMessage(edit);
  }, []);

  // Add refs needed by useChatSessionController
  const chatSessionIdRef = useRef<string | null>(currentChatSessionId);
  const loadedIdSessionRef = useRef<string | null>(currentChatSessionId);
  const submitOnLoadPerformed = useRef<boolean>(false);

  // Access chat state directly from the store
  const currentChatState = useCurrentChatState();
  const isReady = useIsReady();
  const sourcesPanelVisible = useSourcesShown();
  const updateCurrentRightPanel = useChatSessionStore(
    (state) => state.updateCurrentRightPanel
  );
  const selectedNodeForDocDisplay = useSelectedNodeForDocDisplay();
  const rightPanelShown = useRightPanelShown();
  const messageHistory = useCurrentMessageHistory();
  const messageTree = useCurrentMessageTree();
  // A chat opened for the first time has nothing to show until its fetch
  // returns. A cached chat keeps rendering while it refreshes. The store takes
  // the URL's chat one effect late, so that frame counts as loading too.
  const isFetchingChatMessages = useIsFetchingChatMessages();
  const storeSessionId = useChatSessionStore((state) => state.currentSessionId);
  const showFirstOpenLoader =
    messageHistory.length === 0 &&
    (isFetchingChatMessages || storeSessionId !== currentChatSessionId);

  // The mode pins on creation, so lock the toggle whenever a session exists,
  // even an empty one: submitting would reuse it with its pinned mode.
  useEffect(() => {
    setIncognitoLocked(
      messageHistory.length > 0 || currentChatSessionId !== null
    );
  }, [messageHistory.length, currentChatSessionId, setIncognitoLocked]);

  // Leaving an incognito session tears it down, whether the user goes to a
  // fresh chat or straight into another one. Only the id changing tells us
  // this happened, since incognito sessions never enter the sessions list.
  const prevSessionIdForIncognito = useRef(currentChatSessionId);
  useEffect(() => {
    const previous = prevSessionIdForIncognito.current;
    prevSessionIdForIncognito.current = currentChatSessionId;
    if (!previous || previous === currentChatSessionId) return;
    if (!incognitoEnabledRef.current) return;
    // Incognito must clear either way: the user is now in a different chat and
    // the badge would lie. A failure has no client retry path from here, so the
    // orphan sweep is what eventually deletes the context and its uploads.
    void endIncognitoSession(previous).then((tornDown) => {
      if (!tornDown) {
        console.error(
          `Incognito teardown failed for ${previous}; leaving it to the server sweep`
        );
      }
    });
    setIncognitoEnabled(false);
  }, [currentChatSessionId, setIncognitoEnabled]);

  // Best-effort teardown when the tab closes over a live incognito session.
  // sendBeacon survives unload where fetch would be cancelled.
  useEffect(() => {
    const sessionId = currentChatSessionId ?? incognitoSessionId;
    if (!incognitoEnabled || !sessionId) return;
    const handlePageHide = () => {
      navigator.sendBeacon(`/api/chat/end-incognito-session/${sessionId}`);
    };
    const handlePageShow = (event: PageTransitionEvent) => {
      if (!event.persisted) return;
      prevSessionIdForIncognito.current = null;
      const store = useChatSessionStore.getState();
      store.sessions.get(sessionId)?.abortController?.abort();
      store.setCurrentSession(null);
      resetInputBar();
      setIncognitoSessionId(crypto.randomUUID());
      if (currentChatSessionId) {
        navigation.go("/app", { replace: true });
      }
    };
    window.addEventListener("pagehide", handlePageHide);
    window.addEventListener("pageshow", handlePageShow);
    return () => {
      window.removeEventListener("pagehide", handlePageHide);
      window.removeEventListener("pageshow", handlePageShow);
    };
  }, [
    incognitoEnabled,
    currentChatSessionId,
    incognitoSessionId,
    navigation,
    resetInputBar,
    setIncognitoSessionId,
  ]);

  // Determine anchor: second-to-last message (last user message before current response)
  const anchorMessage = messageHistory.at(-2) ?? messageHistory[0];
  const anchorNodeId = anchorMessage?.nodeId;
  // The row keeps the id it was first shown with (see messageRowId).
  const anchorSelector = anchorMessage
    ? `#${messageRowId(anchorMessage)}`
    : undefined;
  // A send glides to the new turn: its message at the top.
  useScrollToNewTurn(
    scrollContainerRef,
    storeSessionId,
    anchorSelector,
    currentChatState === "loading"
  );

  // Auto-scroll preference from user settings. Pause while the
  // typewriter is running its post-finish adaptive drain — the user is
  // reading at that point and a scroll yank as the typewriter speeds up
  // is jarring.
  const autoScrollPreference = user?.preferences?.auto_scroll !== false;
  const isStreamDraining = useCurrentIsStreamDraining();
  // The setting decides whether a running reply is followed. With nothing
  // running, growth is layout settling (an action row, a card growing in),
  // so a view at the end keeps to it, and a reopened chat lands at the end.
  const autoScrollEnabled =
    autoScrollPreference || currentChatState === "input";
  const isStreaming = currentChatState === "streaming";

  const multiModel = useMultiModelChat(llmManager);

  const { wideChat } = useWideChat();

  // The wide width applies only in a conversation. The new-session view keeps
  // the reading width, with the composer centered on screen.
  const wideChatActive =
    wideChat && appPosition.isChat() && !!currentChatSessionId;

  // Auto-fold sidebar when a multi-model message is submitted.
  // Stays collapsed until the user exits multi-model mode (removes models).
  const { folded: sidebarFolded, setFolded } = useSidebarState();
  const preMultiModelFoldedRef = useRef<boolean | null>(null);

  const foldSidebarForMultiModel = useCallback(() => {
    if (preMultiModelFoldedRef.current === null) {
      preMultiModelFoldedRef.current = sidebarFolded;
      setFolded(true);
    }
  }, [sidebarFolded, setFolded]);

  // Restore sidebar when user exits multi-model mode
  useEffect(() => {
    if (
      !multiModel.isMultiModelActive &&
      preMultiModelFoldedRef.current !== null
    ) {
      setFolded(preMultiModelFoldedRef.current);
      preMultiModelFoldedRef.current = null;
    }
  }, [multiModel.isMultiModelActive]);

  // Sync single-model selection to llmManager so the submission path uses
  // the correct provider/version. Guard against echoing derived state back
  // — only call updateCurrentLlm when the selection actually differs from
  // currentLlm, otherwise the initial [] → [currentLlmModel] sync would
  // pin `userHasManuallyOverriddenLLM=true` with whatever was resolved
  // first (often the default model before the session's alt_model loads).
  useEffect(() => {
    if (multiModel.selectedModels.length === 1) {
      const model = multiModel.selectedModels[0]!;
      const current = llmManager.currentLlm;
      if (
        model.provider !== current.provider ||
        model.modelName !== current.modelName ||
        model.name !== current.name ||
        (model.modelConfigurationId ?? null) !==
          (current.modelConfigurationId ?? null)
      ) {
        llmManager.updateCurrentLlm({
          name: model.name,
          provider: model.provider,
          modelName: model.modelName,
          modelConfigurationId: model.modelConfigurationId,
        });
      }
    }
  }, [multiModel.selectedModels]);

  const { onSubmit, stopGenerating, handleMessageSpecificFileUpload } =
    useChatController({
      llmManager,
      toolConfiguration,
      availableAgents: agents,
      activeAgent,
      existingChatSessionId: currentChatSessionId,
      searchParams,
      resetInputBar,
      restoreInputBar,
    });

  const { onMessageSelection, sessionFetchError, queue } =
    useChatSessionController({
      existingChatSessionId: currentChatSessionId,
      searchParams,
      firstMessage,
      setCurrentMessageFiles,
      chatSessionIdRef,
      loadedIdSessionRef,
      chatInputBarRef,
      isInitialLoad,
      submitOnLoadPerformed,
      refreshChatSessions,
      onSubmit,
    });

  // A link can arrive carrying both a prompt and a search scope. Declared here
  // because it submits, so it needs `onSubmit` above it.
  useSendChatMessageFromURL({
    onSubmit,
    deepResearch: deepResearchEnabledForCurrentWorkflow,
    toolConfiguration,
  });

  useSendMessageToParent();
  const loadedChatId = useChatSessionStore((state) =>
    state.currentSessionId !== null &&
    state.sessions.get(state.currentSessionId)?.isLoaded
      ? state.currentSessionId
      : null
  );
  useOpenArtifactFromUrl(loadedChatId, CHAT_FILES_PANEL.openFile);
  const filesPanel = useMemo(
    () => ({ ...CHAT_FILES_PANEL, chatId: storeSessionId }),
    [storeSessionId]
  );

  const retrievalEnabled = useChatSessionSupportsRetrieval();

  // Close the sources panel once it has nothing left to show. The panel is not
  // rendered for an agent that cannot retrieve, so this clears a visible flag
  // left behind by the previous agent.
  useEffect(() => {
    // Already closed.
    if (!sourcesPanelVisible) return;

    // Retrieval is not known yet. Closing now would need a reopen later.
    if (retrievalEnabled === null) return;

    // Not reading a conversation, so there are no sources to show.
    if (!appPosition.isChattable()) {
      updateCurrentRightPanel({ type: "hideSources" });
      return;
    }

    // The agent can retrieve, so it can still cite sources.
    if (retrievalEnabled) return;

    updateCurrentRightPanel({ type: "hideSources" });
  }, [
    sourcesPanelVisible,
    appPosition,
    retrievalEnabled,
    updateCurrentRightPanel,
  ]);

  const handleResubmitLastMessage = useCallback(() => {
    // Grab the last user-type message
    const lastUserMsg = messageHistory
      .slice()
      .reverse()
      .find((m) => m.type === "user");
    if (!lastUserMsg) {
      toast.error(t("noPreviousMessage.toast"));
      return;
    }

    // We call onSubmit, passing a `messageOverride`
    onSubmit({
      message: lastUserMsg.message,
      mentions: lastUserMsg.mentions ?? [],
      currentMessageFiles: resendFiles(lastUserMsg, currentMessageFiles),
      deepResearch:
        deepResearchEnabledForCurrentWorkflow && !multiModel.isMultiModelActive,
      messageIdToResend: lastUserMsg.messageId,
    });
  }, [
    messageHistory,
    onSubmit,
    currentMessageFiles,
    deepResearchEnabledForCurrentWorkflow,
    multiModel.isMultiModelActive,
    t,
  ]);

  if (resolvedUser === null) {
    // Carries the current URL like the layout's redirect does, since both run
    // on the same server render and either may reach the browser first.
    const query = searchParams?.toString();
    redirect(loginPath({ next: query ? `${pathname}?${query}` : pathname }));
  }

  const onChat = useCallback(
    (composed: ComposedMessage) => {
      if (multiModel.isMultiModelActive) {
        foldSidebarForMultiModel();
      }
      resetInputBar();
      onSubmit({
        ...composed,
        currentMessageFiles,
        deepResearch:
          deepResearchEnabledForCurrentWorkflow &&
          !multiModel.isMultiModelActive,
        selectedModels: multiModel.isMultiModelActive
          ? multiModel.selectedModels
          : undefined,
      });
      if (showOnboarding || !onboardingDismissed) {
        finishOnboarding();
      }
    },
    [
      resetInputBar,
      onSubmit,
      currentMessageFiles,
      deepResearchEnabledForCurrentWorkflow,
      multiModel.isMultiModelActive,
      multiModel.selectedModels,
      foldSidebarForMultiModel,
      showOnboarding,
      onboardingDismissed,
      finishOnboarding,
    ]
  );
  const {
    submit: submitQuery,
    state,
    setAppMode,
    reset: resetQuery,
  } = useQueryController();

  const defaultAppMode =
    (user?.preferences?.default_app_mode?.toLowerCase() as "chat" | "search") ??
    "chat";

  const isNewSession = appPosition.isNewSession();

  const isSearch =
    state.phase === "searching" || state.phase === "search-results";
  // Search mode before a search runs too, on a new session only (an agent
  // page always chats), as AppInputBar decides it.
  const isSearchMode =
    isSearch ||
    (isNewSession && state.phase === "idle" && state.appMode === "search");

  // A link that fills the composer with a request (such as a memory edit)
  // asks the assistant, so it opens in chat mode, also over search results.
  const prefilledPrompt = searchParams?.get(SEARCH_PARAM_NAMES.USER_PROMPT);
  // The prompt the chat mode was set for, so the reset runs once per link and
  // not again when a search the user picked changes the query.
  const resetForPrompt = useRef<string | null>(null);
  useEffect(() => {
    if (!isNewSession) return;
    if (prefilledPrompt != null) {
      if (resetForPrompt.current !== prefilledPrompt) {
        resetForPrompt.current = prefilledPrompt;
        resetQuery("chat");
      }
      return;
    }
    // Incognito keeps chat mode (see below); read through the ref, so turning
    // it off does not reset the mode.
    else setAppMode(incognitoEnabledRef.current ? "chat" : defaultAppMode);
  }, [
    isNewSession,
    defaultAppMode,
    prefilledPrompt,
    setAppMode,
    resetQuery,
    incognitoEnabledRef,
  ]);

  // Declared after the default-mode reset so incognito wins the same commit:
  // search mode has its own persistence and no incognito safeguards.
  useEffect(() => {
    if (incognitoEnabled) setAppMode("chat");
  }, [incognitoEnabled, setAppMode]);

  // A document that the chat cites or holds opens in the right panel
  const presentInPanel = useCallback(
    (document: MinimalOnyxDocument) =>
      updateCurrentRightPanel({ type: "openDocument", document }),
    [updateCurrentRightPanel]
  );

  const handleSearchDocumentClick = useCallback(
    (doc: MinimalOnyxDocument) => setPresentingDocument(doc),
    []
  );

  const handleAppInputBarSubmit = useCallback(
    async (composed: ComposerSubmission) => {
      // If we're in an existing chat session, always use chat mode
      // (appMode only applies to new sessions)
      if (currentChatSessionId) {
        resetInputBar();
        onSubmit({
          ...composed,
          currentMessageFiles,
          deepResearch:
            deepResearchEnabledForCurrentWorkflow &&
            !multiModel.isMultiModelActive,
          selectedModels: multiModel.isMultiModelActive
            ? multiModel.selectedModels
            : undefined,
        });
        // An existing chat hides the onboarding steps; a message here must
        // not end onboarding that is still in progress.
        if (!showOnboarding && !onboardingDismissed) {
          finishOnboarding();
        }
        return;
      }

      // For new sessions, let the query controller handle routing.
      // resetInputBar is called inside onChat for chat-routed queries.
      // For search-routed queries, the input bar is intentionally kept
      // so the user can see and refine their search query.
      // Incognito always routes to chat: the search path runs its own
      // persistence and none of the incognito safeguards. Search cannot use
      // mentions, so a message with mentions routes to chat too. The request
      // a link prefilled (such as a memory edit) asks the assistant, even when
      // a saved search preference loaded after the link set chat mode,
      // unless the user picked Search; a message the user wrote follows the
      // mode they chose.
      await submitQuery(composed.message, () => onChat(composed), {
        chatOnly:
          incognitoEnabledRef.current ||
          composed.mentions.length > 0 ||
          (composed.message === prefilledPrompt &&
            !("appMode" in state && state.appMode === "search")),
      });
    },
    [
      prefilledPrompt,
      state,
      currentChatSessionId,
      submitQuery,
      onChat,
      incognitoEnabledRef,
      resetInputBar,
      onSubmit,
      currentMessageFiles,
      deepResearchEnabledForCurrentWorkflow,
      showOnboarding,
      onboardingDismissed,
      finishOnboarding,
      multiModel.isMultiModelActive,
      multiModel.selectedModels,
    ]
  );

  // A stable element, so the panel's memo holds while messages stream
  const sourcesView = useMemo(
    () =>
      retrievalEnabled ? (
        <SourcesPanel setPresentingDocument={presentInPanel} />
      ) : null,
    [retrievalEnabled, presentInPanel]
  );

  const sourcesHaveContent =
    !!retrievalEnabled &&
    selectedNodeForDocDisplay !== null &&
    (messageTree?.get(selectedNodeForDocDisplay)?.documents?.length ?? 0) > 0;

  // A stable element: the app chrome's slot renders again only when one of
  // these inputs changes, not on each streamed packet or panel change
  const rightPanelOpen =
    rightPanelShown && (!!retrievalEnabled || !sourcesPanelVisible);
  const rightPanel = useMemo(
    () => (
      <CurrentChatRightPanel
        open={rightPanelOpen}
        sources={sourcesView}
        hasSources={sourcesHaveContent}
      />
    ),
    [rightPanelOpen, sourcesView, sourcesHaveContent]
  );

  // When no chat session exists but a project is selected, fetch the
  // total tokens for the project's files so upload UX can compare
  // against available context similar to session-based flows.
  const [projectContextTokenCount, setProjectContextTokenCount] = useState(0);
  // Fetch project-level token count when no chat session exists.
  // Note: useEffect cannot be async, so we define an inner async function (run)
  // and invoke it. The `cancelled` guard prevents setting state after the
  // component unmounts or when the dependencies change and a newer effect run
  // supersedes an older in-flight request.
  useEffect(() => {
    let cancelled = false;
    async function run() {
      if (!currentChatSessionId && currentProjectId !== null) {
        try {
          const total = await getProjectTokenCount(currentProjectId);
          if (!cancelled) setProjectContextTokenCount(total || 0);
        } catch {
          if (!cancelled) setProjectContextTokenCount(0);
        }
      } else {
        setProjectContextTokenCount(0);
      }
    }
    run();
    return () => {
      cancelled = true;
    };
  }, [currentChatSessionId, currentProjectId, currentProjectDetails?.files]);

  const isWelcomeFocus =
    (appPosition.isNewSession() || appPosition.isAgent()) &&
    (state.phase === "idle" || state.phase === "classifying");

  const onboardingVisible =
    isWelcomeFocus &&
    isOnboardingResolved &&
    showOnboarding &&
    !onboardingDismissed;
  const { laidOut: onboardingLaidOut, onExited: handleOnboardingExited } =
    useOnboardingLayout(onboardingVisible, isReady);
  const noProvider =
    !llmManager.isLoadingProviders && llmManager.hasAnyProvider === false;
  const onboardingLocksInput = useOnboardingInputLock({
    visible: onboardingVisible,
    noProvider,
    userId: user?.id,
    stepIndex: onboardingState.stepIndex,
  });

  // In a chat, the messages scroll under the composer row, so the scrollbar
  // spans the page. The row's height keeps the last message clear of it.
  const [composerRow, setComposerRow] = useState<HTMLDivElement | null>(null);
  usePublishedHeight(composerRow, "--app-composer-height");

  // Handle error case where no agents are available.
  // Only show this after agents have loaded to prevent flash during initial load.
  if (!activeAgent && !isLoadingAgents) {
    return <NoAgentModal />;
  }

  const hasAgentStarterMessages =
    (activeAgent?.starter_messages?.length ?? 0) > 0;
  // The input bar's disabled rule; suggestion clicks send like it, so they
  // share it.
  const composerDisabled = noProvider || onboardingLocksInput;
  const hasSuggestedQuestions =
    activeAgent?.id === DEFAULT_AGENT_ID &&
    (suggestions?.questions.length ?? 0) > 0;

  const gridStyle = {
    // The chat column's width, set once here: the messages, the first-open
    // skeleton, the greeting row and the composer all read it. Both widths
    // are lengths, so the switch animates instead of jumping. The wide token
    // includes the side gutter (1rem each side at md and up); the reading
    // width does not.
    "--app-chat-column-width": wideChatActive
      ? "calc(var(--width-chat-wide-max) - 2rem)"
      : "var(--width-chat-message-max)",
    // minmax(0, 1fr) (instead of "1fr") lets the single column shrink to the
    // grid's width. A bare "1fr" is minmax(auto, 1fr), whose auto minimum is
    // the content's min-content — wide content (e.g. the onboarding cards) would
    // otherwise blow the column past the viewport and clip the right edge.
    gridTemplateColumns: "minmax(0, 1fr)",
    // Onboarding: welcome floored at content height, form row compressible
    // (scrolls). The bottom row, below the input bar, is half the page less
    // half the bar's resting height (5.5rem, or 2.75rem without the controls
    // row in search mode, as `ChatInputLoader`), so the bar is centered as on
    // the plain welcome screen: no onboarding step, earlier layout or load
    // order can move it.
    gridTemplateRows: onboardingLaidOut
      ? `minmax(min-content, 1fr) minmax(0, max-content) calc(50% - ${isSearchMode ? "1.375rem" : "2.75rem"})`
      : isSearch
        ? "0fr auto 1fr"
        : appPosition.isChat()
          ? "1fr auto 0fr"
          : appPosition.isProject()
            ? "auto auto 1fr"
            : "1fr auto 1fr",
  };

  // The welcome screen waits for the onboarding decision, so it mounts once in
  // its final layout instead of showing the plain input and then sliding it
  // into the onboarding layout. Until then a placeholder holds the input's
  // place.
  const onboardingPending =
    isWelcomeFocus &&
    (userResolution === "loading" || (!!user && !isOnboardingResolved));

  if (!isReady) return <PageLoader />;

  return (
    <PublishedFilesPanelContext.Provider value={filesPanel}>
      <AppPopup />

      {presentingDocument && (
        <PreviewModal
          presentingDocument={presentingDocument}
          onClose={() => setPresentingDocument(null)}
        />
      )}

      <FederatedOAuthModal />

      {/* Mounted whenever the chat loads, so a reply card opens its file
          whatever the Files list holds. Closed, the panel takes no room and
          renders only when its state or files change. A chat that failed to
          load shows no panel. */}
      <RootLayout.RightPanel>
        {sessionFetchError === null && rightPanel}
      </RootLayout.RightPanel>

      <div className="w-full h-full overflow-hidden">
        {/* noPaste: the input bar already uploads pasted files itself. Without
            it react-dropzone handles the same paste again and attaches the
            image twice. noKeyboard: Space on the focused page types into the
            chat input instead of opening the file picker. The root takes focus
            on a click in empty space, so its key and paste props send typing
            there to the chat input. */}
        <Dropzone
          onDrop={(acceptedFiles) =>
            handleMessageSpecificFileUpload(acceptedFiles)
          }
          noClick
          noPaste
          noKeyboard
        >
          {({ getRootProps, isDragActive }) => (
            <div
              className="h-full w-full flex flex-col items-center outline-hidden relative"
              {...getRootProps({ tabIndex: -1 })}
              {...typeToFocus}
            >
              {/* Main content grid — 3 rows, animated */}
              <div
                className="flex-1 w-full grid min-h-0 transition-[grid-template-rows] duration-150 ease-in-out"
                style={gridStyle}
              >
                {/* ── Top row: ChatUI / WelcomeMessage / ProjectUI ── */}
                {/* No horizontal padding: the scroll container reaches the edge so
                    its scrollbar sits flush; non-chat siblings add their own px.
                    A leaving view leaves the flow, so the entering one does
                    not start below it and jump up when it unmounts. */}
                <div
                  className={cn(
                    "row-start-1 col-start-1 min-h-0 overflow-hidden flex flex-col items-center relative *:data-[presence-phase=leaving]:absolute *:data-[presence-phase=leaving]:inset-0",
                    appPosition.isChat() && "row-end-3"
                  )}
                >
                  {/* ChatUI */}
                  <Presence
                    show={
                      appPosition.isChat() &&
                      !!currentChatSessionId &&
                      !!activeAgent &&
                      !sessionFetchError &&
                      !showFirstOpenLoader
                    }
                    from="none"
                    width="full"
                    height="full"
                  >
                    <Section justifyContent="start" gap={0}>
                      {currentChatSessionId && (
                        // Makes room for a docked activity card (`AppChrome`)
                        <div
                          data-activity-room
                          // The composer row's inline padding, so the room
                          // for a docked card matches
                          className="w-full sm:px-4 [&>*]:mx-auto"
                        >
                          <ScheduledRunBanner
                            chatSessionId={currentChatSessionId}
                          />
                        </div>
                      )}
                      {currentChatSessionId && shownSubagentId ? (
                        <SubagentView
                          key={shownSubagentId}
                          sessionId={currentChatSessionId}
                          agentId={shownSubagentId}
                          parentTitle={currentChatSession?.name || null}
                          setPresentingDocument={presentInPanel}
                        />
                      ) : (
                        // The store's session, not the URL's: the store takes
                        // the URL's chat one effect late, and the scroll reset
                        // must see the messages of the chat it opens.
                        <ChatScrollContainer
                          ref={scrollContainerRef}
                          sessionId={storeSessionId ?? undefined}
                          anchorSelector={anchorSelector}
                          autoScroll={autoScrollEnabled}
                          pauseFollowing={isStreamDraining}
                          isStreaming={isStreaming}
                          onScrollButtonVisibilityChange={setShowScrollButton}
                          wide={wideChatActive}
                          overlay={<ChatFind />}
                          footer={
                            <div
                              aria-hidden
                              className="shrink-0 h-(--app-composer-height)"
                            />
                          }
                        >
                          <ChatUI
                            activeAgent={activeAgent!}
                            llmManager={llmManager}
                            deepResearchEnabled={
                              deepResearchEnabledForCurrentWorkflow
                            }
                            setPresentingDocument={presentInPanel}
                            onSubmit={onSubmit}
                            onMessageSelection={onMessageSelection}
                            stopGenerating={stopGenerating}
                            onResubmit={handleResubmitLastMessage}
                            anchorNodeId={anchorNodeId}
                            wideChat={wideChatActive}
                            onEditMessage={editMessage}
                          />
                        </ChatScrollContainer>
                      )}
                    </Section>
                  </Presence>

                  {/* First open: the chat is loading and nothing is cached yet */}
                  <Presence
                    show={
                      appPosition.isChat() &&
                      !!currentChatSessionId &&
                      !sessionFetchError &&
                      showFirstOpenLoader
                    }
                    from="none"
                    width="full"
                    height="full"
                  >
                    <div className="h-full w-full px-2 sm:px-4 pt-6 pb-[calc(3rem+var(--app-composer-height,0px))]">
                      {/* The bottom padding keeps clear of the input bar */}
                      <Section justifyContent="start" gap={0}>
                        <ChatHistoryLoader
                          className={cn(
                            "md:max-w-(--app-chat-column-width)",
                            CHAT_WIDTH_TRANSITION
                          )}
                        />
                      </Section>
                    </div>
                  </Presence>

                  {/* Session fetch error (404 / 403) */}
                  <Presence
                    show={appPosition.isChat() && sessionFetchError !== null}
                    from="none"
                    width="full"
                    height="full"
                  >
                    <div className="h-full w-full px-2 sm:px-4">
                      <Section>
                        {sessionFetchError && (
                          <Section
                            flexDirection="column"
                            alignItems="center"
                            gap={4}
                          >
                            <IllustrationContent
                              illustration={
                                sessionFetchError.type === "access_denied"
                                  ? SvgNoAccess
                                  : SvgNotFound
                              }
                              title={
                                sessionFetchError.type === "not_found"
                                  ? t("sessionNotFound.title")
                                  : sessionFetchError.type === "access_denied"
                                    ? t("sessionAccessDenied.title")
                                    : t("sessionGenericError.title")
                              }
                              description={
                                sessionFetchError.type === "not_found"
                                  ? t("sessionNotFound.description")
                                  : sessionFetchError.type === "access_denied"
                                    ? t("sessionAccessDenied.description")
                                    : sessionFetchError.detail
                              }
                            />
                            <Button
                              {...appPosition.linkToNewSession()}
                              prominence="secondary"
                            >
                              {t("newChatButton.label")}
                            </Button>
                          </Section>
                        )}
                      </Section>
                    </div>
                  </Presence>

                  {/* ProjectUI */}
                  {appPosition.isProject() && (
                    <div className="w-full max-h-[50vh] overflow-y-auto overscroll-y-none px-2 sm:px-4">
                      <ProjectContextPanel
                        projectTokenCount={projectContextTokenCount}
                        agentId={activeAgent?.id}
                        hasAnyProvider={llmManager.hasAnyProvider}
                        setPresentingDocument={setPresentingDocument}
                      />
                    </div>
                  )}

                  {/* WelcomeMessageUI */}
                  <Fade
                    show={isWelcomeFocus && !onboardingPending}
                    className="w-full flex-1 flex flex-col items-center justify-end px-2 sm:px-4"
                  >
                    <Section
                      flexDirection="row"
                      justifyContent="between"
                      alignItems="end"
                      className={cn(
                        "max-w-(--app-chat-column-width)",
                        CHAT_WIDTH_TRANSITION
                      )}
                    >
                      <WelcomeMessage
                        agent={activeAgent}
                        isDefaultAgent={isPlainChat}
                      />
                      {!isSearch &&
                        !(
                          state.phase === "idle" && state.appMode === "search"
                        ) &&
                        activeAgent &&
                        llmManager.hasAnyProvider && (
                          <MultiModelSelector
                            selectedModels={multiModel.selectedModels}
                            onAdd={multiModel.addModel}
                            onRemove={multiModel.removeModel}
                            onReplace={multiModel.replaceModel}
                            temperatureManager={llmManager}
                            reasoningManager={llmManager}
                          />
                        )}
                    </Section>
                    <Spacer rem={1.5} />
                  </Fade>
                </div>

                {/* ── Middle-center: AppInputBar ── */}
                <div
                  ref={setComposerRow}
                  data-testid="app-composer-row"
                  // Makes room for a docked activity card (`AppChrome`)
                  data-activity-room
                  className={cn(
                    "row-start-2 col-start-1 flex flex-col items-center px-2 sm:px-4",
                    // Over the chat's scroll area, which keeps its scrollbar
                    appPosition.isChat() && "relative z-10 pointer-events-none",
                    onboardingLaidOut && "min-h-0",
                    sessionFetchError && "hidden"
                  )}
                >
                  <div
                    className={cn(
                      "relative w-full flex flex-col pointer-events-auto",
                      appPosition.isChat() &&
                        (hasBackground ? "backdrop-blur-md" : "bg-background"),
                      onboardingLaidOut && "min-h-0",
                      "md:max-w-(--app-chat-column-width)",
                      CHAT_WIDTH_TRANSITION
                    )}
                  >
                    {/* Fades the messages that scroll under the composer */}
                    {appPosition.isChat() && !hasBackground && (
                      <div className="absolute bottom-full inset-x-0 h-6 bg-linear-to-t from-background to-transparent pointer-events-none" />
                    )}
                    {/* Scroll to bottom button - positioned absolutely above AppInputBar */}
                    {appPosition.isChat() &&
                      showScrollButton &&
                      !shownSubagentId && (
                        <div className="absolute -top-11 self-center">
                          <Button
                            icon={SvgChevronDown}
                            onClick={handleScrollToBottom}
                            aria-label={
                              jumpToLatestReason
                                ? undefined
                                : t("scrollToBottomButton.label")
                            }
                            prominence="secondary"
                            size="sm"
                            rounding="full"
                          >
                            {jumpToLatestReason
                              ? t(
                                  `scrollToBottomButton.reason.${jumpToLatestReason}`
                                )
                              : undefined}
                          </Button>
                        </div>
                      )}

                    {/* OnboardingUI */}
                    {onboardingLaidOut && (
                      // The scroll container stays the column's flex child, so
                      // a short screen scrolls the steps instead of overflowing.
                      <ShadowDiv
                        variant="mask"
                        // 8px of side room: onboarding steps slide in from the
                        // end side without being clipped or scrolling sideways.
                        className="overscroll-contain -mx-2 px-2 overflow-x-hidden"
                      >
                        <Presence
                          show={onboardingVisible}
                          // The height opens before the fade-in and closes
                          // after the fade-out, so the greeting moves smoothly.
                          grow
                          onExited={handleOnboardingExited}
                        >
                          <OnboardingFlow
                            handleHideOnboarding={hideOnboarding}
                            handleFinishOnboarding={finishOnboarding}
                            state={onboardingState}
                            actions={onboardingActions}
                          />
                          {/* Inside the panel, so `grow` closes it too. */}
                          <Spacer rem={1.5} />
                        </Presence>
                      </ShadowDiv>
                    )}

                    {/*
                      # Note (@raunakab)

                      `shadow-box-01` on AppInputBar extends ~14px below the element
                      (2px offset + 12px blur). Because the content area in
                      `RootLayout` (@opal/layouts) uses `overflow-auto`, shadows
                      that exceed the container bounds are clipped.

                      The animated spacer divs above and below the AppInputBar
                      provide 14px of breathing room so the shadow renders fully.
                      They transition between h-0 and h-[14px] depending on whether
                      the classification is "search" (spacer above) or "chat"
                      (spacer below).

                      There is a corresponding note inside the Footer in
                      `AppChrome.tsx` that explains why the Footer removes its
                      top padding during chat to compensate for this extra space.
                    */}
                    <div className={cn(onboardingLaidOut && "shrink-0")}>
                      <div
                        className={cn(
                          "transition-all duration-150 ease-in-out overflow-hidden",
                          isSearch ? "h-[14px]" : "h-0"
                        )}
                      />
                      {onboardingPending ? (
                        <ChatInputLoader controls={!isSearchMode} />
                      ) : currentChatSessionId && shownSubagentId ? (
                        <SubagentBar
                          sessionId={currentChatSessionId}
                          agentId={shownSubagentId}
                        />
                      ) : (
                        <>
                          {appPosition.isChat() && activeAgent && (
                            <div className="pb-1">
                              <MultiModelSelector
                                selectedModels={multiModel.selectedModels}
                                onAdd={multiModel.addModel}
                                onRemove={multiModel.removeModel}
                                onReplace={multiModel.replaceModel}
                                temperatureManager={llmManager}
                                reasoningManager={llmManager}
                              />
                            </div>
                          )}
                          <AppInputBar
                            queue={queue}
                            toolConfiguration={toolConfiguration}
                            ref={chatInputBarRef}
                            deepResearchEnabled={
                              deepResearchEnabledForCurrentWorkflow
                            }
                            toggleDeepResearch={toggleDeepResearch}
                            isMultiModelActive={multiModel.isMultiModelActive}
                            llmManager={llmManager}
                            initialMessage={
                              searchParams?.get(
                                SEARCH_PARAM_NAMES.USER_PROMPT
                              ) || ""
                            }
                            stopGenerating={stopGenerating}
                            onSubmit={handleAppInputBarSubmit}
                            chatState={currentChatState}
                            activeAgent={activeAgent}
                            handleFileUpload={handleMessageSpecificFileUpload}
                            setPresentingDocument={setPresentingDocument}
                            disabled={composerDisabled}
                          />
                        </>
                      )}
                      <div
                        className={cn(
                          "transition-all duration-150 ease-in-out overflow-hidden",
                          appPosition.isChat() ? "h-[14px]" : "h-0"
                        )}
                      />
                    </div>
                  </div>
                </div>

                {/* ── Bottom: SearchResults + SourceFilter / Suggestions / ProjectChatList ── */}
                <div
                  className={cn(
                    "row-start-3 min-h-0 flex flex-col items-center w-full px-2 sm:px-4",
                    // The onboarding row has a fixed height, so the agent's
                    // description and starters scroll when they do not fit.
                    onboardingLaidOut ? "overflow-y-auto" : "overflow-hidden"
                  )}
                >
                  {/* Agent description below input */}
                  {(appPosition.isNewSession() || appPosition.isAgent()) &&
                    !isPlainChat &&
                    !onboardingPending && (
                      <>
                        <Spacer rem={1} />
                        <AgentDescription agent={activeAgent} />
                        <Spacer rem={1.5} />
                      </>
                    )}
                  {/* ProjectChatSessionList */}
                  {appPosition.isProject() && (
                    <div className="w-full max-w-(--app-page-main-content-width) h-full overflow-y-auto overscroll-y-none mx-auto">
                      <ProjectChatSessionList />
                    </div>
                  )}

                  {/* SuggestionsUI */}
                  <Fade
                    show={
                      (appPosition.isNewSession() || appPosition.isAgent()) &&
                      !onboardingPending &&
                      !isSearchMode &&
                      (hasAgentStarterMessages || hasSuggestedQuestions)
                    }
                    className="h-full flex-1 w-full max-w-(--app-page-main-content-width)"
                  >
                    <Spacer rem={0.5} />
                    <Suggestions
                      onChat={onChat}
                      disabled={
                        composerDisabled ||
                        currentChatState !== "input" ||
                        currentMessageFiles.some((file) =>
                          isFilePending(file.status)
                        )
                      }
                    />
                  </Fade>

                  {/* SearchUI */}
                  <Fade
                    show={isSearch}
                    className="h-full flex-1 w-full max-w-(--app-page-main-content-width) px-1 flex flex-col"
                  >
                    <Spacer rem={0.75} />
                    <SearchUI onDocumentClick={handleSearchDocumentClick} />
                  </Fade>
                </div>
              </div>
              {isDragActive && <FileDropOverlay />}
            </div>
          )}
        </Dropzone>
      </div>
    </PublishedFilesPanelContext.Provider>
  );
}
