"use client";

import { isFixtureId } from "@/lib/dev/fixtureIds";
import {
  redirect,
  useNavigation,
  usePathname,
  useSearchParams,
  ShownOnly,
  useKeptPageShown,
} from "@opal/navigation";
import { DevChatTools } from "@/sections/dev/DevChatTools";
import { SourceMetadata, ValidSources } from "@/lib/connectors/types/source";
import { loginPath } from "@/lib/auth/paths";
import { endIncognitoSession } from "@/app/app/services/lib";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { SEARCH_PARAM_NAMES } from "@/app/app/services/searchParams";
import { MENTION_TRIGGER } from "@/lib/chat/mentions";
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
import ToolRequestsDock from "@/sections/chat/ToolRequestsDock";
import ReadAloudCard from "@/sections/input/ReadAloudCard";
import { buildModelProviderLookup } from "@/lib/languageModels/options";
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
import { WidgetSendContext } from "@/sections/chat/WidgetCard";
import { useWidgetSend } from "@/lib/chat/submitUserText";
import useChatController from "@/hooks/useChatController";
import { useDropNewChatChromeOnOpen } from "@/lib/chat/browser/hooks";
import useMultiModelChat from "@/hooks/useMultiModelChat";
import MultiModelSelector from "@/sections/model-selector/MultiModelSelector";
import { useActiveAgent } from "@/lib/agents/hooks";
import useChatSessionController from "@/hooks/useChatSessionController";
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
import { LastProject, useProjectsContext } from "@/lib/projects/providers";
import type {
  ComposedMessage,
  MessageEdit,
  UnsentMessage,
} from "@/lib/chat/types";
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
import { useQueryController } from "@/providers/QueryControllerProvider";
import WelcomeMessage from "@/app/app/components/WelcomeMessage";
import ChatUI from "@/sections/chat/ChatUI";
import ChatShell, { ChatComposerSpacer } from "@/sections/chat/ChatShell";
import ScheduledRunBanner from "@/sections/scheduledTasks/ScheduledRunBanner";
import { CHAT_COLUMN_WIDTH } from "@/lib/chat/layout";
import { useWideChat } from "@/providers/WideChatProvider";
import { paidTierGated } from "@/ce";
import EESearchUI from "@/ee/sections/SearchUI";
const SearchUI = paidTierGated(EESearchUI);
import { motion, AnimatePresence } from "motion/react";
import { useTranslations } from "next-intl";
import {
  TYPE_TO_FOCUS_PAGE_PROPS,
  typeToFocusHandlers,
  useTypeToFocusOutsidePage,
  type TypeToFocusHandlers,
} from "@/lib/chat/typeToFocus";
import { usePlaygroundReadOnly } from "@/lib/playground-trial/hooks";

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
  useDropNewChatChromeOnOpen();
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
  const playgroundReadOnly = usePlaygroundReadOnly();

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
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- router replace that drops the project param when the URL also picks an agent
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

  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- shows a toast for files the projects context failed to upload, then clears them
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
  const pageShown = useKeptPageShown();

  // An unresolved agent reads as plain chat, so a named-agent layout never
  // flashes for an agent that is not there yet.
  const isPlainChat = !activeAgent || isAssistant(activeAgent);

  const scrollContainerRef = useRef<ChatScrollContainerHandle>(null);
  const { hasBackground } = useAppBackground();
  const [showScrollButton, setShowScrollButton] = useState(false);
  const [describedAgent, setDescribedAgent] = useState(activeAgent);
  const jumpToLatestReason = useJumpToLatestReason(showScrollButton);

  const [scrollButtonSessionId, setScrollButtonSessionId] =
    useState(currentChatSessionId);
  if (scrollButtonSessionId !== currentChatSessionId) {
    setScrollButtonSessionId(currentChatSessionId);
    setShowScrollButton(false);
  }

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
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- publishes the derived lock to the incognito provider that the top-bar toggle reads
  useEffect(() => {
    setIncognitoLocked(
      messageHistory.length > 0 || currentChatSessionId !== null
    );
  }, [messageHistory.length, currentChatSessionId, setIncognitoLocked]);

  // Leaving an incognito session tears it down, whether the user goes to a
  // fresh chat or straight into another one. Only the id changing tells us
  // this happened, since incognito sessions never enter the sessions list.
  const prevSessionIdForIncognito = useRef(currentChatSessionId);
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- ends the server incognito session when the chat session id changes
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
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- ends the incognito session on pagehide and resets chat on return from the browser cache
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
  useScrollToNewTurn(
    scrollContainerRef,
    storeSessionId,
    anchorSelector,
    currentChatState === "loading"
  );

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

  // Removing a model is the only way out of multi-model mode, so the
  // sidebar fold from the multi-model submit is restored here.
  const { removeModel } = multiModel;
  const multiModelCount = multiModel.selectedModels.length;
  const handleRemoveModel = useCallback(
    (index: number) => {
      removeModel(index);
      if (multiModelCount <= 2 && preMultiModelFoldedRef.current !== null) {
        setFolded(preMultiModelFoldedRef.current);
        preMultiModelFoldedRef.current = null;
      }
    },
    [removeModel, multiModelCount, setFolded]
  );

  // Sync single-model selection to llmManager so the submission path uses
  // the correct provider/version. Guard against echoing derived state back
  // — only call updateCurrentLlm when the selection actually differs from
  // currentLlm, otherwise the initial [] → [currentLlmModel] sync would
  // pin `userHasManuallyOverriddenLLM=true` with whatever was resolved
  // first (often the default model before the session's alt_model loads).
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- syncs the selected model with the LLM manager used for submissions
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

  // Not while another window shows over this page, which is kept hidden, and
  // not while a chat that failed to load hides the input.
  useTypeToFocusOutsidePage(
    chatInputBarRef,
    pageShown && sessionFetchError === null
  );

  // A link can arrive carrying both a prompt and a search scope. Declared here
  // because it submits, so it needs `onSubmit` above it.
  useSendChatMessageFromURL({
    onSubmit,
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
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- clears the sources flag in the chat session store once the panel has nothing to show
  useEffect(() => {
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
      messageIdToResend: lastUserMsg.messageId,
    });
  }, [messageHistory, onSubmit, currentMessageFiles, t]);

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

  // What a link puts in a new chat's composer: a message (`?user-prompt=`),
  // or a skill picked as from the `/` menu (`?skill=`, `skillChatHref`).
  const linkContent = useMemo((): ComposedMessage | null => {
    const skill = searchParams?.get(SEARCH_PARAM_NAMES.SKILL);
    if (skill)
      return {
        message: `${MENTION_TRIGGER}${skill} `,
        mentions: [{ type: "skill", name: skill, index: 0 }],
      };
    const prompt = searchParams?.get(SEARCH_PARAM_NAMES.USER_PROMPT);
    return prompt ? { message: prompt, mentions: [] } : null;
  }, [searchParams]);

  // A link that fills the composer (a request such as a memory edit, or a
  // skill) asks the assistant, so it opens in chat mode, also over search
  // results.
  const prefilledPrompt = linkContent?.message ?? null;
  // The link the chat mode was set for, so the reset runs once per link and
  // not again when a search the user picked changes the query.
  const resetForPrompt = useRef<string | null>(null);
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- resets the query controller mode for each new session and prefilled prompt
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
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- forces the query controller to chat mode while the incognito provider is on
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
      // If we're in an existing chat session, always use chat mode
      // (appMode only applies to new sessions)
      if (currentChatSessionId) {
        resetInputBar();
        onSubmit({
          ...composed,
          currentMessageFiles,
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
      showOnboarding,
      onboardingDismissed,
      finishOnboarding,
      multiModel.isMultiModelActive,
      multiModel.selectedModels,
    ]
  );

  const sendWidgetPrompt = useWidgetSend({
    chatState: currentChatState,
    queue,
    isMultiModelActive: multiModel.isMultiModelActive,
    llmManager,
    onSubmit,
    selectedModels: multiModel.isMultiModelActive
      ? multiModel.selectedModels
      : undefined,
  });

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
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- fetches the server token count when the project or its files change and ignores stale responses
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

  const modelProviderLookup = useMemo(
    () => buildModelProviderLookup(llmManager.llmProviders),
    [llmManager.llmProviders]
  );

  // Handle error case where no agents are available.
  // Only show this after agents have loaded to prevent flash during initial load.
  if (!activeAgent && !isLoadingAgents) {
    return (
      <ShownOnly>
        <NoAgentModal />
      </ShownOnly>
    );
  }

  const hasAgentStarterMessages =
    (activeAgent?.starter_messages?.length ?? 0) > 0;
  // The input bar's disabled rule; suggestion clicks send like it, so they
  // share it.
  const composerDisabled =
    noProvider || onboardingLocksInput || playgroundReadOnly;
  const hasSuggestedQuestions =
    activeAgent?.id === DEFAULT_AGENT_ID &&
    (suggestions?.questions.length ?? 0) > 0;

  // The welcome screen waits for the onboarding decision, so it mounts once in
  // its final layout instead of showing the plain input and then sliding it
  // into the onboarding layout. Until then a placeholder holds the input's
  // place.
  const onboardingPending =
    isWelcomeFocus &&
    (userResolution === "loading" || (!!user && !isOnboardingResolved));

  // The row over the input bar. One selector serves the greeting's page, a
  // project's page and the chat, so it stays in place when the first message
  // starts the chat.
  const showGreeting = isWelcomeFocus && !onboardingPending;
  // The description leaves with the agent it described: the next page's
  // agent can have none.
  const showAgentDescription =
    (appPosition.isNewSession() || appPosition.isAgent()) &&
    !isPlainChat &&
    !onboardingPending;
  if (showAgentDescription && describedAgent !== activeAgent)
    setDescribedAgent(activeAgent);
  const showModelSelector =
    !!activeAgent &&
    (appPosition.isChat()
      ? !onboardingPending && !shownSubagentId
      : ((showGreeting && !isSearchMode) || appPosition.isProject()) &&
        llmManager.hasAnyProvider === true);

  if (!isReady) return <PageLoader />;

  const example =
    process.env.NODE_ENV === "development" &&
    [currentChatSessionId, currentProjectId, activeAgent?.id].some(isFixtureId);
  const transcriptProps = {
    activeAgent: activeAgent!,
    llmManager,
    setPresentingDocument: presentInPanel,
    onSubmit,
    onMessageSelection,
    stopGenerating,
    onResubmit: handleResubmitLastMessage,
    anchorNodeId,
    wideChat: wideChatActive,
    onEditMessage: editMessage,
  };

  return (
    <PublishedFilesPanelContext.Provider value={filesPanel}>
      {/* These render outside the page's box, which is hidden while another
          window shows. */}
      <ShownOnly>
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
      </ShownOnly>

      <div className="w-full h-full overflow-hidden">
        <Dropzone
          disabled={example}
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
              {...(example ? {} : typeToFocus)}
              {...TYPE_TO_FOCUS_PAGE_PROPS}
            >
              <ChatShell
                // This page is kept, hidden, while a shared chat shows: it
                // keeps the chat's layout then, so the composer does not
                // glide down again on the way back to a chat.
                inChat={appPosition.isChattable()}
                wide={wideChatActive}
                rows={
                  isSearch
                    ? "search"
                    : appPosition.isChattable()
                      ? "chat"
                      : appPosition.isProject()
                        ? "project"
                        : "welcome"
                }
                onboarding={
                  onboardingLaidOut
                    ? isSearchMode
                      ? "search"
                      : "chat"
                    : undefined
                }
                composerHidden={sessionFetchError !== null || example}
                composerTopSpace={isSearch}
                jumpToLatest={{
                  show:
                    appPosition.isChat() &&
                    showScrollButton &&
                    !shownSubagentId,
                  onClick: handleScrollToBottom,
                  reason: jumpToLatestReason
                    ? t(`scrollToBottomButton.reason.${jumpToLatestReason}`)
                    : undefined,
                }}
                transcript={
                  <>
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
                            // The composer row's inline padding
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
                            overlay={
                              <ShownOnly>
                                <ChatFind />
                              </ShownOnly>
                            }
                            footer={<ChatComposerSpacer />}
                          >
                            <WidgetSendContext.Provider
                              value={sendWidgetPrompt}
                            >
                              {process.env.NODE_ENV === "development" ? (
                                <DevChatTools
                                  key={storeSessionId}
                                  example={example}
                                  previewDocument={setPresentingDocument}
                                  scrollToTurn={() =>
                                    scrollContainerRef.current?.scrollToNewTurn()
                                  }
                                  {...transcriptProps}
                                />
                              ) : (
                                <ChatUI {...transcriptProps} />
                              )}
                            </WidgetSendContext.Provider>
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
                          <ChatHistoryLoader className={CHAT_COLUMN_WIDTH} />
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
                  </>
                }
                top={
                  <Presence show={appPosition.isProject()} from="none">
                    <div className="w-full max-h-[50vh] overflow-y-auto overscroll-y-none px-2 sm:px-4">
                      <LastProject current={appPosition.isProject()}>
                        <ProjectContextPanel
                          projectTokenCount={projectContextTokenCount}
                          agentId={activeAgent?.id}
                          hasAnyProvider={llmManager.hasAnyProvider}
                          setPresentingDocument={setPresentingDocument}
                        />
                      </LastProject>
                    </div>
                  </Presence>
                }
                ingress={
                  appPosition.isChat() &&
                  !onboardingPending && (
                    <>
                      <ToolRequestsDock
                        modelProviderLookup={modelProviderLookup}
                        onEmptied={() => chatInputBarRef.current?.focus()}
                      />
                      {!shownSubagentId && <ReadAloudCard />}
                    </>
                  )
                }
                greeting={
                  <Fade show={showGreeting}>
                    <WelcomeMessage
                      agent={activeAgent}
                      isDefaultAgent={isPlainChat}
                    />
                  </Fade>
                }
                composerTop={
                  showModelSelector && (
                    <MultiModelSelector
                      selectedModels={multiModel.selectedModels}
                      onAdd={multiModel.addModel}
                      onRemove={handleRemoveModel}
                      onReplace={multiModel.replaceModel}
                      temperatureManager={llmManager}
                      reasoningManager={llmManager}
                    />
                  )
                }
                composerHeader={
                  onboardingLaidOut && (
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
                        <Spacer rem={1.5} />
                      </Presence>
                    </ShadowDiv>
                  )
                }
                composer={
                  example ? null : (
                    <>
                      {onboardingPending ? (
                        <ChatInputLoader controls={!isSearchMode} />
                      ) : currentChatSessionId && shownSubagentId ? (
                        <SubagentBar
                          sessionId={currentChatSessionId}
                          agentId={shownSubagentId}
                        />
                      ) : (
                        <>
                          <AppInputBar
                            queue={queue}
                            toolConfiguration={toolConfiguration}
                            ref={chatInputBarRef}
                            isMultiModelActive={multiModel.isMultiModelActive}
                            llmManager={llmManager}
                            initialContent={linkContent}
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
                    </>
                  )
                }
                bottom={
                  <>
                    <Presence show={showAgentDescription} from="none">
                      <Spacer rem={1} />
                      <AgentDescription
                        agent={
                          showAgentDescription ? activeAgent : describedAgent
                        }
                      />
                      <Spacer rem={1.5} />
                    </Presence>
                    <Presence
                      show={appPosition.isProject()}
                      from="none"
                      height="full"
                    >
                      <div className="w-full max-w-(--app-page-main-content-width) h-full overflow-y-auto overscroll-y-none mx-auto">
                        <LastProject current={appPosition.isProject()}>
                          <ProjectChatSessionList />
                        </LastProject>
                      </div>
                    </Presence>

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
                  </>
                }
              />
              {isDragActive && <FileDropOverlay />}
            </div>
          )}
        </Dropzone>
      </div>
    </PublishedFilesPanelContext.Provider>
  );
}
