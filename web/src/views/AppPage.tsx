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
  const shownSubagentId = appPosition.isChat()
    ? (searchParams?.get(SEARCH_PARAM_NAMES.SUBAGENT_ID) ?? null)
    : null;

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
  const { user: resolvedUser } = useCurrentUser();

  const activeAgent = useActiveAgent();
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

  const {
    incognitoEnabled,
    incognitoEnabledRef,
    incognitoSessionId,
    setIncognitoSessionId,
    setIncognitoEnabled,
    setIncognitoLocked,
  } = useIncognito();
  const { isLoading: isLoadingProjects } = useProjects();
  const activeProject = useActiveProject();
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
  const typeToFocus: TypeToFocusHandlers = {
    onKeyDown: (event) => typeToFocusHandlers(chatInputBarRef).onKeyDown(event),
    onPaste: (event) => typeToFocusHandlers(chatInputBarRef).onPaste(event),
  };

  const isPlainChat = !activeAgent || isAssistant(activeAgent);

  const scrollContainerRef = useRef<ChatScrollContainerHandle>(null);
  const { hasBackground } = useAppBackground();
  const [showScrollButton, setShowScrollButton] = useState(false);
  const jumpToLatestReason = useJumpToLatestReason(showScrollButton);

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

  const chatSessionIdRef = useRef<string | null>(currentChatSessionId);
  const loadedIdSessionRef = useRef<string | null>(currentChatSessionId);
  const submitOnLoadPerformed = useRef<boolean>(false);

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
  const isFetchingChatMessages = useIsFetchingChatMessages();
  const storeSessionId = useChatSessionStore((state) => state.currentSessionId);
  const showFirstOpenLoader =
    messageHistory.length === 0 &&
    (isFetchingChatMessages || storeSessionId !== currentChatSessionId);

  useEffect(() => {
    setIncognitoLocked(
      messageHistory.length > 0 || currentChatSessionId !== null
    );
  }, [messageHistory.length, currentChatSessionId, setIncognitoLocked]);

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

  const anchorMessage = messageHistory.at(-2) ?? messageHistory[0];
  const anchorNodeId = anchorMessage?.nodeId;
  const anchorSelector = anchorMessage
    ? `#${messageRowId(anchorMessage)}`
    : undefined;
  useScrollToNewTurn(
    scrollContainerRef,
    storeSessionId,
    anchorSelector,
    currentChatState === "loading"
  );

  const autoScrollPreference = user?.preferences?.auto_scroll !== false;
  const isStreamDraining = useCurrentIsStreamDraining();
  const autoScrollEnabled =
    autoScrollPreference || currentChatState === "input";
  const isStreaming = currentChatState === "streaming";

  const multiModel = useMultiModelChat(llmManager);

  const { wideChat } = useWideChat();

  const wideChatActive =
    wideChat && appPosition.isChat() && !!currentChatSessionId;

  const { folded: sidebarFolded, setFolded } = useSidebarState();
  const preMultiModelFoldedRef = useRef<boolean | null>(null);

  const foldSidebarForMultiModel = useCallback(() => {
    if (preMultiModelFoldedRef.current === null) {
      preMultiModelFoldedRef.current = sidebarFolded;
      setFolded(true);
    }
  }, [sidebarFolded, setFolded]);

  useEffect(() => {
    if (
      !multiModel.isMultiModelActive &&
      preMultiModelFoldedRef.current !== null
    ) {
      setFolded(preMultiModelFoldedRef.current);
      preMultiModelFoldedRef.current = null;
    }
  }, [multiModel.isMultiModelActive]);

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
    if (!sourcesPanelVisible) return;

    if (retrievalEnabled === null) return;

    if (!appPosition.isChattable()) {
      updateCurrentRightPanel({ type: "hideSources" });
      return;
    }

    if (retrievalEnabled) return;

    updateCurrentRightPanel({ type: "hideSources" });
  }, [
    sourcesPanelVisible,
    appPosition,
    retrievalEnabled,
    updateCurrentRightPanel,
  ]);

  const handleResubmitLastMessage = useCallback(() => {
    const lastUserMsg = messageHistory
      .slice()
      .reverse()
      .find((m) => m.type === "user");
    if (!lastUserMsg) {
      toast.error(t("noPreviousMessage.toast"));
      return;
    }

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
  const { submit: submitQuery, state, setAppMode } = useQueryController();

  const defaultAppMode =
    (user?.preferences?.default_app_mode?.toLowerCase() as "chat" | "search") ??
    "chat";

  const isNewSession = appPosition.isNewSession();

  const isSearch =
    state.phase === "searching" || state.phase === "search-results";
  const isSearchMode =
    isSearch ||
    (isNewSession && state.phase === "idle" && state.appMode === "search");

  useEffect(() => {
    if (isNewSession) setAppMode(defaultAppMode);
  }, [isNewSession, defaultAppMode, setAppMode]);

  useEffect(() => {
    if (incognitoEnabled) setAppMode("chat");
  }, [incognitoEnabled, setAppMode]);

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
      // mentions, so a message with mentions routes to chat too.
      await submitQuery(composed.message, () => onChat(composed), {
        chatOnly: incognitoEnabledRef.current || composed.mentions.length > 0,
      });
    },
    [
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

  const [composerRow, setComposerRow] = useState<HTMLDivElement | null>(null);
  usePublishedHeight(composerRow, "--app-composer-height");

  if (!activeAgent && !isLoadingAgents) {
    return <NoAgentModal />;
  }

  const hasAgentStarterMessages =
    (activeAgent?.starter_messages?.length ?? 0) > 0;
  const composerDisabled = noProvider || onboardingLocksInput;
  const hasSuggestedQuestions =
    activeAgent?.id === DEFAULT_AGENT_ID &&
    (suggestions?.questions.length ?? 0) > 0;

  const gridStyle = {
    "--app-chat-column-width": wideChatActive
      ? "calc(var(--width-chat-wide-max) - 2rem)"
      : "var(--width-chat-message-max)",
    gridTemplateColumns: "minmax(0, 1fr)",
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

      <RootLayout.RightPanel>
        {sessionFetchError === null && rightPanel}
      </RootLayout.RightPanel>

      <div className="w-full h-full overflow-hidden">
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
              <div
                className="flex-1 w-full grid min-h-0 transition-[grid-template-rows] duration-150 ease-in-out"
                style={gridStyle}
              >
                <div
                  className={cn(
                    "row-start-1 col-start-1 min-h-0 overflow-hidden flex flex-col items-center relative *:data-[presence-phase=leaving]:absolute *:data-[presence-phase=leaving]:inset-0",
                    appPosition.isChat() && "row-end-3"
                  )}
                >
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
                        <div
                          data-activity-room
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

                <div
                  ref={setComposerRow}
                  data-testid="app-composer-row"
                  data-activity-room
                  className={cn(
                    "row-start-2 col-start-1 flex flex-col items-center px-2 sm:px-4",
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
                    {appPosition.isChat() && !hasBackground && (
                      <div className="absolute bottom-full inset-x-0 h-6 bg-linear-to-t from-background to-transparent pointer-events-none" />
                    )}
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

                    {onboardingLaidOut && (
                      <ShadowDiv
                        variant="mask"
                        className="overscroll-contain -mx-2 px-2 overflow-x-hidden"
                      >
                        <Presence
                          show={onboardingVisible}
                          grow
                          onExited={handleOnboardingExited}
                        >
                          <OnboardingFlow
                            handleHideOnboarding={hideOnboarding}
                            handleFinishOnboarding={finishOnboarding}
                            state={onboardingState}
                            actions={onboardingActions}
                          />
                          <Spacer rem={1.5} />
                        </Presence>
                      </ShadowDiv>
                    )}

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

                <div
                  className={cn(
                    "row-start-3 min-h-0 flex flex-col items-center w-full px-2 sm:px-4",
                    onboardingLaidOut ? "overflow-y-auto" : "overflow-hidden"
                  )}
                >
                  {(appPosition.isNewSession() || appPosition.isAgent()) &&
                    !isPlainChat &&
                    !onboardingPending && (
                      <>
                        <Spacer rem={1} />
                        <AgentDescription agent={activeAgent} />
                        <Spacer rem={1.5} />
                      </>
                    )}
                  {appPosition.isProject() && (
                    <div className="w-full max-w-(--app-page-main-content-width) h-full overflow-y-auto overscroll-y-none mx-auto">
                      <ProjectChatSessionList />
                    </div>
                  )}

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
