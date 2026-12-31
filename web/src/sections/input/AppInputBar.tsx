"use client";

import { useMicBlocked } from "@/lib/voice/hooks";
import { useManagesModels, useNoModelsTooltip } from "@/lib/common/hooks";

import { useKeptPageShown, useNavigation } from "@opal/navigation";
import { Section } from "@opal/layouts";
import { useHeldValue } from "@opal/hooks";
import { IconLoader } from "@opal/loaders";
import React, {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { useTranslations } from "next-intl";
import { MinimalAgent } from "@/lib/agents/types";
import { LlmManager } from "@/lib/hooks";
import { useContentEditable } from "@/hooks/useContentEditable";
import { useAvailableSources } from "@/lib/connectors/hooks";
import { MinimalOnyxDocument } from "@/lib/search/types";
import { ChatState } from "@/app/app/types";
import { useQueuedMessageNavigation } from "@/hooks/useQueuedMessageNavigation";
import type { ToolConfigurationHandle } from "@/lib/tools/hooks";
import { effectiveChatPreference } from "@/lib/tools/chat";
import { useAppPosition } from "@/lib/navigation/hooks";
import { settleChatSession } from "@/lib/chat/settleChatSession";
import type {
  ChatSessionQueue,
  ComposedMessage,
  Mention,
  MessageEdit,
  PendingChatMessage,
  UnsentMessage,
} from "@/lib/chat/types";
import { useSubmitUserText } from "@/lib/chat/submitUserText";
import { MAX_MENTIONS_PER_MESSAGE } from "@/lib/chat/types";
import {
  useDraft,
  draftKey,
  readDraft,
  writeDraft,
  getChatDraftGeneration,
} from "@/hooks/useDraft";
import { getPastedFilesIfNoText } from "@/lib/clipboard";
import { AgentTileAvatars, PasteTiles, TaskBoxes } from "@/lib/chat/components";
import EntryPickerPopover from "@/sections/input/EntryPickerPopover";
import { useChatSkills, useEntryPicker } from "@/lib/skills/hooks";
import type { PickerEntry, PickerSections } from "@/lib/skills/picker";
import {
  stopAgentChip,
  useAgentChip,
  useAgentStates,
  useAgents,
} from "@/lib/agents/hooks";
import { DEFAULT_AGENT_ID } from "@/lib/constants";
import type { CaretText } from "@/lib/contentEditable";
import {
  AGENT_TRIGGER,
  agentMentionCount,
  agentMentionFits,
  filterMentionEntries,
  MENTION_TRIGGER,
  mentionAgents,
  mentionKey,
  placeMentions,
  trimComposedMessage,
} from "@/lib/chat/mentions";
import { checkUserOwnsAgent } from "@/lib/agents/utils";
import { useActiveProject } from "@/lib/projects/hooks";
import { useAgentChatIntegrations } from "@/lib/integrations/hooks";
import type { MemberIntegration } from "@/lib/integrations/types";
import { cn, markdown } from "@opal/utils";
import { ADMIN_ROUTES } from "@/lib/admin-routes";
import { usePermissionAuthority } from "@/lib/permissions/hooks";
import { Permission } from "@/lib/types";
import { firstStrongTextDir } from "@/lib/rehypeDirection";
import { Disabled } from "@opal/core";
import { useUser } from "@/providers/UserProvider";
import { useSettings } from "@/lib/settings/hooks";
import { useProjectsContext } from "@/lib/projects/providers";
import { useHeldUploadsSettled } from "@/lib/projects/hooks";
import { FileCard } from "@/sections/cards/FileCard";
import {
  cancelUpload,
  dropHeldUploads,
  holdUploads,
  releaseUploads,
} from "@/lib/projects/uploadProgress";
import { EditMessageBanner } from "@/sections/input/EditMessageBanner";
import { ProjectFile, UserFileStatus } from "@/lib/projects/types";
import {
  fileDescriptorToProjectFile,
  isFilePending,
} from "@/lib/projects/utils";
import FilePickerPopover from "@/refresh-components/popovers/FilePickerPopover";
import ChatApprovalModeMenu from "@/sections/approvals/ChatApprovalModeMenu";
import { ToolsPopover } from "@/lib/tools/components";
import IntegrationConnectPrompt from "@/sections/plugins/IntegrationConnectPrompt";
import { getIconForAction } from "@/app/app/services/actionUtils";
import {
  SvgArrowUp,
  SvgGlobe,
  SvgMicrophone,
  SvgPaperclip,
  SvgSearch,
  SvgStop,
  SvgX,
  SvgRefreshCw,
} from "@opal/icons";
import {
  Button,
  MessageCard,
  Presence,
  SelectButton,
  ShadowDiv,
  Spacer,
  Text,
} from "@opal/components";
import { useQueryController } from "@/providers/QueryControllerProvider";
import { useIncognito } from "@/providers/IncognitoProvider";
import MicrophoneButton from "@/sections/input/MicrophoneButton";
import Waveform from "@/components/voice/Waveform";
import { useVoiceMode } from "@/providers/VoiceModeProvider";
import { useVoiceStatus } from "@/hooks/useVoiceStatus";
import {
  useChatSessionStore,
  useCurrentMessageHistory,
  useCurrentMessageTree,
  useCurrentResponseStopped,
} from "@/app/app/stores/useChatSessionStore";
import { useComposerHistory, useWaitingQuestionIds } from "@/lib/chat/hooks";
import { usePlaygroundReadOnly } from "@/lib/playground-trial/hooks";
import { useSalesHandoff } from "@/lib/playground-sales/hooks";
import { withSalesTail } from "@/lib/playground-sales/utils";
import QueuedMessageBar from "@/sections/input/QueuedMessageBar";
import { handleInputNavKeys } from "@/sections/input/inputBarKeys";
import { shouldStopOnEscape } from "@/lib/chat/typeToFocus";
import { customizeTabHref } from "@/lib/customize/paths";

export interface AppInputBarHandle {
  reset: () => void;
  /** Puts back a question that failed to send, unless a newer draft exists. */
  restore: (unsent: UnsentMessage) => void;
  focus: () => void;
  /** Focuses the input and pastes the clipboard data at its end. */
  paste: (data: DataTransfer) => void;
  /** Loads a sent question into the composer and sets the draft aside. */
  editMessage: (edit: MessageEdit) => void;
  /** Up or Down pressed on the page: focuses the composer and recalls the
   *  sent question before or after the one it shows. */
  recall: (direction: "previous" | "next") => void;
}

/** What the composer sends. An edit names the sent question it replaces. */
export type ComposerSubmission = ComposedMessage & {
  messageIdToResend?: number;
};

export interface AppInputBarProps {
  /** What a link puts in a new chat's composer: a message and the skills it
   * picks, as from the `/` menu. It fills the composer once the composer
   * takes input and the menu offers each picked skill, unless the user typed
   * first. It never loads or saves the chat's draft. */
  initialContent?: ComposedMessage | null;
  stopGenerating: () => void;
  onSubmit: (submission: ComposerSubmission) => void;
  llmManager: LlmManager;
  chatState: ChatState;

  activeAgent: MinimalAgent | undefined;

  handleFileUpload: (files: File[]) => void;
  setPresentingDocument?: (document: MinimalOnyxDocument) => void;
  isMultiModelActive?: boolean;
  /**
   * Locks the composer: it shows as usual under a mask, takes no input and
   * does not write the shared attachments or the chat's draft.
   */
  disabled?: boolean;
  /**
   * Why the locked composer is locked, shown on hover. Without it, the
   * tooltip shows only for a missing model or the playground's read-only
   * week.
   */
  lockedTooltip?: string;
  /**
   * The onboarding flow shows. It sets up the model, so the locked bar does
   * not offer a second way to do it.
   */
  onboarding?: boolean;
  /**
   * Owned by the surface rather than read here, because the send path reads
   * the same one and two instances would drift.
   */
  toolConfiguration: ToolConfigurationHandle;
  persistDraft?: boolean;
  ref?: React.Ref<AppInputBarHandle>;
  tabReadingEnabled?: boolean;
  currentTabUrl?: string | null;
  onToggleTabReading?: () => void;
  /** Pending input of the current chat; a disabled queue makes input wait for the response. */
  queue: ChatSessionQueue;
}

interface ChatDraft extends ComposedMessage {
  // Uploaded files only; a file still uploading has no stable id.
  files?: ProjectFile[];
  /** The sent question this draft edits, and the draft set aside for it. */
  edit?: DraftEdit;
}

interface DraftEdit {
  messageId: number;
  stash: ChatDraft;
}

// Older drafts are plain text, or have mentions without an `index`.
type StoredChatDraft = ChatDraft | string;

function toChatDraft(draft: StoredChatDraft): ChatDraft {
  return typeof draft === "string" ? { message: draft, mentions: [] } : draft;
}

function toStoredChatDraft(
  composed: ComposedMessage,
  files: ProjectFile[],
  edit: DraftEdit | null = null
): ChatDraft {
  const draft: ChatDraft = {
    message: composed.message,
    mentions: composed.mentions,
    files: files.filter(
      (file) =>
        file.status === UserFileStatus.COMPLETED ||
        file.status === UserFileStatus.SKIPPED ||
        (file.status !== UserFileStatus.UPLOADING && isFilePending(file.status))
    ),
  };
  if (edit)
    draft.edit = {
      messageId: edit.messageId,
      stash: toStoredChatDraft(edit.stash, edit.stash.files ?? []),
    };
  return draft;
}

function isChatDraftEmpty(draft: StoredChatDraft): boolean {
  const { message, files, edit } = toChatDraft(draft);
  return !message.trim() && !files?.length && !edit;
}

/**
 * The composer scope that the shared attachment list belongs to. The list
 * lives in `ProjectsProvider`, which outlives each composer, so a composer
 * that mounts for another chat must not keep or save the files it finds.
 */
let attachmentsScope: string | null = null;

const NO_FILES: ProjectFile[] = [];
const keepFiles: React.Dispatch<React.SetStateAction<ProjectFile[]>> = () => {};

const AppInputBar = React.memo(function AppInputBar({
  initialContent = null,
  persistDraft = true,
  stopGenerating,
  onSubmit,
  chatState,
  activeAgent,
  handleFileUpload,
  llmManager,
  isMultiModelActive,
  setPresentingDocument,
  disabled = false,
  lockedTooltip,
  onboarding = false,
  toolConfiguration,
  ref,
  tabReadingEnabled,
  currentTabUrl,
  onToggleTabReading,
  queue,
}: AppInputBarProps) {
  const t = useTranslations("chat.input");
  const { incognitoEnabled, incognitoSessionId } = useIncognito();
  const [isRecording, setIsRecording] = useState(false);
  const [audioLevel, setAudioLevel] = useState(0);
  const stopRecordingRef = useRef<(() => Promise<string | null>) | null>(null);
  const currentSessionId = useChatSessionStore(
    (state) => state.currentSessionId
  );
  const [checkingSessions, setCheckingSessions] = useState<Set<string>>(
    () => new Set()
  );
  const isCheckingCompletion =
    currentSessionId !== null && checkingSessions.has(currentSessionId);
  const responding = chatState === "loading" || chatState === "streaming";
  // Once the stop packet arrives, Stop would reach a finished stream.
  const responseStopped = useCurrentResponseStopped();
  const canStopGeneration = responding && !responseStopped;
  const tReadiness = useTranslations("chat.readiness");
  const noModelsTooltip = useNoModelsTooltip();
  const managesModels = useManagesModels();
  const queuedMessages = queue.messages;

  // Escape stops the running response, as Stop does, unless something took
  // the key first: an edit, the mention picker, a queue highlight or an open
  // dialog or menu.
  const stopOnEscape = useRef<() => void>(() => {});
  stopOnEscape.current = () => {
    stopTTS({ manual: true });
    stopGenerating();
  };
  // A kept chat page stays mounted, hidden, while another page shows.
  const pageShown = useKeptPageShown();
  useEffect(() => {
    if (!canStopGeneration || !pageShown) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (shouldStopOnEscape(event, inputRef.current)) stopOnEscape.current();
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [canStopGeneration, pageShown]);
  // Typing during an edit's withdrawal would collide with the returned text.
  const [editWithdrawalSession, setEditWithdrawalSession] = useState<
    string | null
  >(null);
  const withdrawingForEdit =
    editWithdrawalSession !== null &&
    editWithdrawalSession === currentSessionId;
  const [editing, setEditing] = useState<DraftEdit | null>(null);
  // The queue's last error stays on its card through the card's exit.
  const [shownQueueError, setShownQueueError] = useState(queue.error ?? "");
  if (queue.error && queue.error !== shownQueueError)
    setShownQueueError(queue.error);
  const editingRef = useRef(editing);
  useEffect(() => {
    editingRef.current = editing;
  }, [editing]);
  const { user, isAdmin } = useUser();
  const sendDelivery = user?.preferences.interrupt_on_send
    ? "interrupt"
    : "send";
  const inputWrapperRef = useRef<HTMLDivElement>(null);
  // Composer history is made below, from this hook's output.
  const composerEditedRef = useRef<() => void>(() => {});
  const handleContentChange = useCallback(
    () => composerEditedRef.current(),
    []
  );
  const {
    ref: inputRef,
    message,
    mentions,
    setMessage,
    clearMessage,
    insertMentionTile,
    appendMentionTile,
    handleInput,
    handleCompositionStart,
    handleCompositionEnd,
    pasteText,
    handleCopy,
    handleCut,
    setCursorToEnd,
    handleTileMouseDown,
    handleTileClick,
    handleTileKeyDown,
    pasteTiles,
    taskBoxes,
    toggleTask,
    removeTile,
    tilePopover,
    dismissTilePopover,
    updateTileText,
    expandTile,
  } = useContentEditable({
    initialContent: "",
    wrapperRef: inputWrapperRef,
    pasteTilesEnabled: user?.preferences?.paste_as_tile ?? true,
    onContentChange: handleContentChange,
    disabled,
  });

  // Something is mentioned only when picked from the `/` menu, which puts a
  // mention tile in the input. The tiles are the mentions: undo, cut and
  // code that replaces the text all change them with the text.
  const composed = useMemo(
    (): ComposedMessage => ({ message, mentions }),
    [message, mentions]
  );
  const { state } = useQueryController();
  const isClassifying = state.phase === "classifying";
  const isSearchActive =
    state.phase === "searching" || state.phase === "search-results";
  const {
    stopTTS,
    isTTSPlaying,
    isManualTTSPlaying,
    isTTSLoading,
    isAwaitingAutoPlaybackStart,
    isTTSMuted,
    toggleTTSMute,
  } = useVoiceMode();
  const { sttEnabled } = useVoiceStatus();
  const micBlocked = useMicBlocked();
  const isVoicePlaybackActive =
    isTTSPlaying || isTTSLoading || isAwaitingAutoPlaybackStart;
  const isVoicePlaybackControllable = isVoicePlaybackActive && !isRecording;
  const isTTSActuallySpeaking = isTTSPlaying || isManualTTSPlaying;
  const appPosition = useAppPosition();
  const navigation = useNavigation();
  const isNewSession = appPosition.isNewSession();
  const appMode = state.phase === "idle" ? state.appMode : undefined;
  const isSearchMode = (isNewSession && appMode === "search") || isSearchActive;

  // A new chat that the user started with an agent (a pinned row, the agent
  // page, a starter or `?agentId=N`) shows it as the chip in the greeting.
  const { key: chipKey, agent: chipAgent } = useAgentChip();
  const { agents } = useAgents();
  // The new chat's agent can wait on the user's agent states; a send waits
  // with it.
  const agentStates = useAgentStates();
  const agentPending =
    !activeAgent && agentStates.isLoading && !agentStates.error;
  // The server refuses agents in a project chat and in an incognito chat.
  const activeProject = useActiveProject();
  // While the agent's questions wait, typed text answers them instead of
  // starting a turn, also while a foreground part of the response runs.
  const questionWaits = useWaitingQuestionIds().length > 0;
  // An answer is text only, so no agent can run with it.
  const agentTilesOffered =
    (appPosition.chat() !== null || chipKey !== null) &&
    activeProject === null &&
    !incognitoEnabled &&
    !isSearchMode &&
    !questionWaits;
  const namesAgents = agentMentionCount(mentions) > 0;
  const questionRefusesAgents = questionWaits && namesAgents && !editing;
  // The server refuses a message that names agents with several models.
  const agentsNeedOneModel = Boolean(isMultiModelActive) && namesAgents;

  // These turns get no sandbox tools, which most built-ins need. The menu
  // also leaves out deep research there, though the server still lists it.
  const chatSkills = useChatSkills({
    builtIns: !isMultiModelActive && !incognitoEnabled,
  });
  // The `/` menu offers the agent's connected integrations after the skills.
  const integrationCatalog = useAgentChatIntegrations(activeAgent?.id);
  // At the limit of distinct mentions, the `/` menu offers only what is
  // already picked; a menu with no match stays closed.
  const mentionEntries = useMemo(() => {
    const integrations = integrationCatalog.integrations
      .filter((integration) => integration.status.state === "connected")
      .map((integration) => ({ kind: "integration" as const, integration }));
    const picked = new Set(mentions.map(mentionKey));
    if (picked.size < MAX_MENTIONS_PER_MESSAGE)
      return { skills: chatSkills.entries.skills, integrations };
    return {
      skills: chatSkills.entries.skills.filter((skill) =>
        picked.has(`skill:${skill.name}`)
      ),
      integrations: integrations.filter(({ integration }) =>
        picked.has(`integration:${integration.id}`)
      ),
    };
  }, [chatSkills.entries, integrationCatalog.integrations, mentions]);
  // Each mention kind maps its picker entry kind; the `/` and `@` menus
  // share it.
  const insertMention = useCallback(
    (entry: PickerEntry, token: CaretText) =>
      insertMentionTile(
        entry.kind === "agent"
          ? {
              type: "agent",
              persona_id: entry.agent.id,
              name: entry.agent.name,
            }
          : entry.kind === "skill"
            ? { type: "skill", name: entry.name }
            : {
                type: "integration",
                integration_id: entry.integration.id,
                name: entry.integration.name,
              },
        token
      ),
    [insertMentionTile]
  );
  // A pick from the Integrations menu goes after the text, as `/name `.
  const appendIntegrationMention = useCallback(
    (integration: MemberIntegration) => {
      const mention: Mention = {
        type: "integration",
        integration_id: integration.id,
        name: integration.name,
      };
      const picked = new Set(mentions.map(mentionKey));
      if (
        !picked.has(mentionKey(mention)) &&
        picked.size >= MAX_MENTIONS_PER_MESSAGE
      )
        return;
      appendMentionTile(mention);
    },
    [mentions, appendMentionTile]
  );
  const mentionPicker = useEntryPicker({
    trigger: MENTION_TRIGGER,
    entries: mentionEntries,
    filter: filterMentionEntries,
    onSelect: insertMention,
  });

  useEffect(() => {
    if (!message) mentionPicker.reset();
  }, [message, mentionPicker.reset]);

  const filesWrapperRef = useRef<HTMLDivElement>(null);
  const filesContentRef = useRef<HTMLDivElement>(null);
  const containerRef = useRef<HTMLDivElement>(null);
  // At the agent limit, the `@` menu offers no agent and stays closed. It
  // leaves out the chat's own agent and each agent the text names already.
  const {
    stateOf,
    isLoading: statesLoading,
    error: statesError,
    guest,
  } = agentStates;
  const pinnedIds = user?.preferences?.pinned_assistants;
  const menuAgents = useMemo(
    () =>
      mentionAgents(agents, {
        pinnedIds: pinnedIds ?? [],
        // A guest has no agent states: the server lists only what it can
        // use.
        canAdd:
          guest || statesLoading || statesError
            ? undefined
            : (agentId) => stateOf(agentId) !== undefined,
        addedOrOwn: (agent) =>
          !!stateOf(agent.id)?.active || checkUserOwnsAgent(user, agent),
      }),
    [agents, pinnedIds, guest, statesLoading, statesError, stateOf, user]
  );
  const agentEntries = useMemo((): PickerSections => {
    const named = new Set(
      mentions.flatMap((mention) =>
        mention.type === "agent" ? [mention.persona_id] : []
      )
    );
    // The chat's agent answers anyway: a new chat's chip, else the session's.
    const chatAgentId = activeAgent?.id;
    const offered =
      agentTilesOffered && agentMentionFits(mentions)
        ? menuAgents.filter(
            (agent) =>
              agent.id !== DEFAULT_AGENT_ID &&
              agent.id !== chatAgentId &&
              !named.has(agent.id)
          )
        : [];
    return {
      skills: [],
      integrations: [],
      agents: offered.map((agent) => ({ kind: "agent", agent })),
    };
  }, [agentTilesOffered, mentions, menuAgents, activeAgent?.id]);
  const agentPicker = useEntryPicker({
    trigger: AGENT_TRIGGER,
    entries: agentEntries,
    filter: filterMentionEntries,
    onSelect: insertMention,
  });
  const pickerOpen = mentionPicker.open || agentPicker.open;
  const combinedSettingsData = useSettings();
  // Without a model the composer is locked; its tooltip says who can fix it.
  // In the playground's read-only week it is locked too, with that reason.
  // A reload of the providers keeps the last answer.
  const noModels = useHeldValue(
    !llmManager.isLoadingProviders && !llmManager.hasAnyProvider,
    llmManager.isLoadingProviders
  );
  const readOnly = usePlaygroundReadOnly();
  const readOnlyHandoff = useSalesHandoff("read-only");
  // Always given, so the lock's tooltip stays mounted and a change of
  // state never remounts the composer; it shows only with a given reason,
  // without models or in the read-only week.
  const lockReason = lockedTooltip
    ? lockedTooltip
    : readOnly
      ? withSalesTail(t("appInputBar.readOnly.tooltip"), readOnlyHandoff)
      : noModelsTooltip("chat");
  // Locked only for the missing model: the bar offers the way to set one up,
  // unless the onboarding flow is that way.
  const offersSetUp =
    disabled && noModels && !lockedTooltip && !readOnly && !onboarding;

  const activePlaceholder = readOnly
    ? t("appInputBar.input.readOnlyPlaceholder")
    : queuedMessages.length > 0 && !message
      ? t("appInputBar.input.queuedPlaceholder")
      : isRecording
        ? t("appInputBar.input.listeningPlaceholder")
        : isVoicePlaybackActive
          ? t("appInputBar.input.speakingPlaceholder", {
              appName: combinedSettingsData.appName,
            })
          : isSearchMode
            ? t("appInputBar.input.searchPlaceholder")
            : // New members learn of `@` where it offers an agent.
              (agentEntries.agents?.length ?? 0) > 0
              ? t("appInputBar.input.agentPlaceholder")
              : t("appInputBar.input.placeholder");

  const chatSessionId = appPosition.chat();
  const projectIdForDraft = appPosition.project();
  const agentIdForDraft = appPosition.agent();
  const draftConversation =
    chatSessionId ??
    (projectIdForDraft !== null
      ? `new:project:${projectIdForDraft}`
      : agentIdForDraft !== null
        ? `new:agent:${agentIdForDraft}`
        : "new");
  const draftGeneration = useRef(getChatDraftGeneration()).current;
  const draftOwner = user?.id ? `${user.tenant_id ?? ""}:${user.id}` : null;
  const chatDraftStorageKey = draftOwner
    ? draftKey("chat", `${draftOwner}:${draftConversation}`)
    : null;
  const composerScope =
    !persistDraft ||
    disabled ||
    incognitoEnabled ||
    isSearchMode ||
    initialContent
      ? null
      : chatDraftStorageKey;
  const scopeFor = (owner: string | null) =>
    JSON.stringify([
      draftConversation,
      owner,
      incognitoEnabled,
      incognitoEnabled ? incognitoSessionId : null,
    ]);
  const editorScope = scopeFor(draftOwner);
  const scopeBeforeUser = scopeFor(null);
  const submitScopeFor = (scope: string) =>
    JSON.stringify([scope, isSearchMode]);
  const submitScope = submitScopeFor(editorScope);
  const submitScopeBeforeUser = submitScopeFor(scopeBeforeUser);
  const {
    draft: chatDraft,
    loaded: chatDraftLoaded,
    save: saveChatDraft,
    clear: clearChatDraft,
  } = useDraft<StoredChatDraft>({
    key: composerScope,
    isEmpty: isChatDraftEmpty,
    storage: "local",
    debounceMs: 0,
  });
  // The attachment list belongs to the open chat's composer. A locked
  // composer, such as a shared chat's beside the kept-alive chat page,
  // neither shows nor changes it.
  const projects = useProjectsContext();
  const currentMessageFiles = disabled
    ? NO_FILES
    : projects.currentMessageFiles;
  const setCurrentMessageFiles = disabled
    ? keepFiles
    : projects.setCurrentMessageFiles;
  const draftSeededRef = useRef(false);
  const skipNextDraftSaveRef = useRef(false);
  const previousScopeRef = useRef(editorScope);
  // Snapshot of the input, read non-reactively in the restore effect so
  // seeding doesn't re-run on every keystroke, and after awaits.
  const composedRef = useRef(composed);
  const [heldSendKey, setHeldSendKey] = useState<string | null>(null);
  const answeringRef = useRef(false);
  const isRecordingRef = useRef(isRecording);
  // Text returned after an unmount goes to the chat's draft instead.
  const mountedRef = useRef(true);
  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  useEffect(() => {
    composedRef.current = composed;
  }, [composed]);

  useEffect(() => {
    draftSeededRef.current = false;
    skipNextDraftSaveRef.current = false;
  }, [composerScope]);

  useEffect(() => {
    if (previousScopeRef.current === editorScope) return;
    const userLoaded = previousScopeRef.current === scopeBeforeUser;
    previousScopeRef.current = editorScope;
    if (!disabled) attachmentsScope = editorScope;
    // The composer takes input before the user loads, so that input is the
    // loaded user's: the text, the files and a held send of text stay. A held
    // send of files alone ends, because the user's draft can now fill the text.
    if (userLoaded) {
      const hasText = Boolean(composedRef.current.message.trim());
      setHeldSendKey((held) =>
        held === submitScopeBeforeUser && hasText ? submitScope : null
      );
      return;
    }
    setHeldSendKey(null);
    dropHeldUploads(editingRef.current?.stash.files ?? []);
    setEditing(null);
    clearMessage();
    setCurrentMessageFiles([]);
  }, [
    editorScope,
    scopeBeforeUser,
    submitScope,
    submitScopeBeforeUser,
    disabled,
    clearMessage,
    setCurrentMessageFiles,
  ]);

  // No draft restores before the user loads, so a composer that mounts then
  // drops the files that a composer of another chat left.
  useEffect(() => {
    if (disabled || draftOwner !== null || attachmentsScope === editorScope)
      return;
    if (attachmentsScope !== null) setCurrentMessageFiles([]);
    attachmentsScope = editorScope;
  }, [disabled, draftOwner, editorScope, setCurrentMessageFiles]);

  // A link's content fills the composer once it takes input and the `/`
  // menu offers each skill it picks, with the caret at its end. It runs
  // after the scope reset above, so a composer that stays mounted fills
  // for the new chat. Text the user typed while it waited stays, and the
  // link fills nothing.
  const seededContent = useRef<string | null>(null);
  useEffect(() => {
    if (!initialContent) {
      seededContent.current = null;
      return;
    }
    const key = JSON.stringify([editorScope, initialContent]);
    if (disabled || seededContent.current === key) return;
    // The editor's own text: `message` can still hold the text the scope
    // reset above just cleared.
    if (inputRef.current?.textContent?.trim()) {
      seededContent.current = key;
      return;
    }
    const offered = initialContent.mentions.every(
      (mention) =>
        mention.type !== "skill" ||
        chatSkills.entries.skills.some((skill) => skill.name === mention.name)
    );
    if (!offered) return;
    seededContent.current = key;
    // The user did not send the link's text, so a held send of files alone ends.
    setHeldSendKey(null);
    setMessage(initialContent.message, initialContent.mentions);
  }, [disabled, initialContent, editorScope, chatSkills.entries, setMessage]);

  // Restore once read: a URL prompt wins and a non-empty input is never
  // clobbered.
  useEffect(() => {
    if (!chatDraftLoaded || draftSeededRef.current) return;
    draftSeededRef.current = true;
    const draft = chatDraft === null ? null : toChatDraft(chatDraft);
    const hasMessage = Boolean(composedRef.current.message.trim());
    skipNextDraftSaveRef.current = !hasMessage;
    // Files left by a composer of another chat (e.g. before a visit to
    // Settings) give way to this chat's draft files.
    const ownsFiles = attachmentsScope === editorScope;
    attachmentsScope = editorScope;
    setCurrentMessageFiles((files) =>
      ownsFiles && (files.length > 0 || hasMessage)
        ? files
        : (draft?.files ?? [])
    );
    if (draft && !hasMessage) {
      setMessage(draft.message, draft.mentions, { focus: false });
      setEditing(draft.edit ?? null);
    }
  }, [
    chatDraftLoaded,
    chatDraft,
    editorScope,
    setMessage,
    setCurrentMessageFiles,
  ]);

  const handleRecordingChange = useCallback((nextIsRecording: boolean) => {
    isRecordingRef.current = nextIsRecording;
    setIsRecording(nextIsRecording);
  }, []);

  // An answer takes no files, so the composer holds a message with files.
  const questionRefusesFiles = questionWaits && currentMessageFiles.length > 0;
  const userText = useSubmitUserText({
    chatState,
    queue,
    isMultiModelActive: Boolean(isMultiModelActive),
    llmManager,
  });

  function beginEdit(
    messageId: number,
    edited: ComposedMessage,
    files: ProjectFile[]
  ) {
    if (!editing) holdUploads(currentMessageFiles);
    setHeldSendKey(null);
    setEditing({
      messageId,
      stash: editing?.stash ?? {
        ...(composerHistory.heldDraft ?? composedRef.current),
        files: currentMessageFiles,
      },
    });
    setMessage(edited.message, edited.mentions);
    setCurrentMessageFiles(files);
    setCursorToEnd();
  }

  // An upload of the set-aside draft that settles updates the draft, so the
  // saved draft keeps the uploaded file.
  const heldUploadsSettled = useHeldUploadsSettled();
  useEffect(() => {
    if (
      !editing?.stash.files?.some(
        (file) => file.status === UserFileStatus.UPLOADING
      )
    )
      return;
    const files = releaseUploads(editing.stash.files);
    setEditing({ ...editing, stash: { ...editing.stash, files } });
  }, [heldUploadsSettled]);

  function endEdit(stash: ChatDraft) {
    setHeldSendKey(null);
    setEditing(null);
    setMessage(stash.message, stash.mentions);
    setCurrentMessageFiles(releaseUploads(stash.files ?? []));
  }

  // A switch to another version hides the edited message, and a resend of a
  // hidden message fails, so the edit ends and the draft comes back. A
  // message not loaded yet, such as one older than the first page, counts
  // as shown.
  const messageTree = useCurrentMessageTree();
  const messageHistory = useCurrentMessageHistory();
  // The chat's sent questions, oldest first, which Up and Down recall.
  const sentQuestions = useMemo(
    () =>
      messageHistory
        .filter((entry) => entry.type === "user")
        .map((entry) => ({
          nodeId: entry.nodeId,
          message: entry.message,
          mentions: entry.mentions ?? [],
        })),
    [messageHistory]
  );
  const composerHistory = useComposerHistory({
    scope: editorScope,
    scopeBeforeUser,
    history: sentQuestions,
    composed,
    setMessage,
    inputRef,
  });
  useEffect(() => {
    composerEditedRef.current = composerHistory.markEdited;
  });
  // A recalled message is not the draft: the draft stays what the user
  // typed before the first Up.
  const draftToSave = composerHistory.heldDraft ?? composed;

  useEffect(() => {
    if (
      !chatDraftLoaded ||
      !draftSeededRef.current ||
      draftGeneration !== getChatDraftGeneration()
    )
      return;
    if (skipNextDraftSaveRef.current) {
      skipNextDraftSaveRef.current = false;
      return;
    }
    saveChatDraft(toStoredChatDraft(draftToSave, currentMessageFiles, editing));
  }, [
    draftToSave,
    currentMessageFiles,
    chatDraftLoaded,
    draftGeneration,
    saveChatDraft,
    editing,
  ]);
  const editedMessageId = editing?.messageId;
  const editedMessageShown = useMemo(() => {
    if (editedMessageId === undefined || !messageTree) return true;
    const loaded = Array.from(messageTree.values()).some(
      (message) => message.messageId === editedMessageId
    );
    return (
      !loaded ||
      messageHistory.some((message) => message.messageId === editedMessageId)
    );
  }, [editedMessageId, messageTree, messageHistory]);
  useEffect(() => {
    if (editing && !editedMessageShown) endEdit(editing.stash);
  }, [editedMessageShown]);

  function submitMessage(composed: ComposedMessage) {
    if (!composed.message.trim() && !sendsFilesAlone) return;
    if (isMultiModelActive && agentMentionCount(composed.mentions) > 0) return;
    const submitted = trimComposedMessage(composed);
    // An edit resends its message, so it waits for the chat to be idle.
    const route = editing
      ? chatState === "input"
        ? "send"
        : null
      : userText.route(currentMessageFiles.length > 0);
    if (route === "answer") {
      if (questionRefusesAgents) return;
      void answerQuestion(submitted);
      return;
    }
    if (route !== "send") return;
    if (!toolConfiguration.optionsLoaded || agentPending) {
      setHeldSendKey(submitScope);
      return;
    }
    // Stop TTS first to prevent overlapping voices.
    stopTTS();
    if (editing) {
      onSubmit({ ...submitted, messageIdToResend: editing.messageId });
      endEdit(editing.stash);
      return;
    }
    void userText.submit(submitted, {
      send: async (composed) => {
        onSubmit(composed);
        clearChatDraft();
        return true;
      },
    });
  }

  // Expose reset and focus methods to parent via ref
  React.useImperativeHandle(ref, () => ({
    reset: () => {
      dropHeldUploads(editing?.stash.files ?? []);
      setEditing(null);
      clearMessage();
      clearChatDraft();
    },
    restore: (unsent: UnsentMessage) => {
      if (unsent.messageIdToResend !== undefined) {
        beginEdit(unsent.messageIdToResend, unsent, unsent.files);
        return;
      }
      // Keep a draft the user started while the failed send was pending.
      if (message.trim() || currentMessageFiles.length > 0) return;
      setMessage(unsent.message, unsent.mentions);
      setCurrentMessageFiles(unsent.files);
      setCursorToEnd();
      // A send that created the chat moved to its URL, so the composer
      // switches to that chat's draft next and clears the input. The
      // message goes into that draft too.
      const sessionId = useChatSessionStore.getState().currentSessionId;
      if (
        composerScope &&
        draftOwner &&
        sessionId &&
        sessionId !== draftConversation
      ) {
        writeDraft(
          draftKey("chat", `${draftOwner}:${sessionId}`),
          toStoredChatDraft(unsent, unsent.files),
          isChatDraftEmpty,
          "local"
        );
      }
    },
    focus: () => {
      // A locked composer's tooltip opens on focus, which the user did not ask for.
      if (disabled) return;
      inputRef.current?.focus();
      setCursorToEnd();
    },
    paste: (data: DataTransfer) => {
      if (disabled) return;
      inputRef.current?.focus();
      setCursorToEnd();
      pasteClipboard(data);
    },
    recall: (direction: "previous" | "next") => {
      if (disabled || editing || pickerOpen) return;
      inputRef.current?.focus();
      setCursorToEnd();
      composerHistory.recall(direction);
    },
    editMessage: (edit: MessageEdit) => {
      if (disabled || chatState !== "input" || withdrawingForEdit) return;
      beginEdit(
        edit.messageId,
        edit,
        edit.files.map(fileDescriptorToProjectFile)
      );
    },
  }));

  // A new chat starts empty, unless a link fills it.
  const fromLink = initialContent !== null;
  useEffect(() => {
    if (isNewSession && !fromLink) {
      clearMessage();
    }
  }, [isNewSession, fromLink]);

  const { clearPreferredTool } = toolConfiguration;
  const preference = effectiveChatPreference({
    requestedToolId: toolConfiguration.preferredToolId,
    requestedAction: toolConfiguration.preferredAction,
    agent: activeAgent,
    isIntegrationEnabled: toolConfiguration.isIntegrationEnabled,
  });
  const preferredToolId =
    preference?.type === "capability" ? preference.tool_id : null;
  const preferredTool =
    (preferredToolId !== null &&
      activeAgent?.tools.find((tool) => tool.id === preferredToolId)) ||
    null;
  // The button of the preferred tool keeps its last tool while it leaves.
  const [shownPreferredTool, setShownPreferredTool] = useState(preferredTool);
  if (preferredTool && preferredTool.id !== shownPreferredTool?.id) {
    setShownPreferredTool(preferredTool);
  }

  // A file isn't queryable until processing completes, so gate send on it.
  const hasPendingFiles = useMemo(
    () => currentMessageFiles.some((file) => isFilePending(file.status)),
    [currentMessageFiles]
  );

  // The composer sends a normal message; tests read this as idle.
  const acceptsSend =
    chatState === "input" && !disabled && !isClassifying && !hasPendingFiles;

  useEffect(() => {
    if (
      heldSendKey !== submitScope ||
      !toolConfiguration.optionsLoaded ||
      agentPending ||
      hasPendingFiles ||
      disabled
    )
      return;
    setHeldSendKey(null);
    submitMessage(composedRef.current);
  }, [
    heldSendKey,
    submitScope,
    toolConfiguration.optionsLoaded,
    agentPending,
    hasPendingFiles,
    disabled,
  ]);

  // Attached files are a message by themselves: the user does not have to
  // type text to send them. An answer, a queued message and a search take no
  // files, so only a normal send does this.
  const sendsFilesAlone =
    chatState === "input" &&
    !isSearchMode &&
    !questionWaits &&
    currentMessageFiles.length > 0;

  // Text typed while Onyx responds becomes pending input, unless it
  // answers the agent's questions.
  const hasPendingInput =
    responding && Boolean(message.trim()) && !questionWaits && !editing;
  // The main button sends the text then, so Stop has its own button.
  const showStop =
    canStopGeneration &&
    (hasPendingInput || (questionWaits && Boolean(message.trim())));
  const canSubmitPending =
    !isSearchMode && userText.route(currentMessageFiles.length > 0) === "queue";

  const pendingMessageHint = t(
    incognitoEnabled
      ? "appInputBar.pendingMessages.incognitoHint"
      : !queue.enabled
        ? "appInputBar.pendingMessages.waitHint"
        : currentMessageFiles.length > 0
          ? "appInputBar.pendingMessages.attachmentsHint"
          : queue.needsResponseSelection
            ? "appInputBar.pendingMessages.chooseResponseHint"
            : isMultiModelActive
              ? "appInputBar.pendingMessages.multiModelHint"
              : sendDelivery === "interrupt"
                ? "appInputBar.pendingMessages.interruptHint"
                : namesAgents
                  ? "appInputBar.pendingMessages.queueHint"
                  : "appInputBar.pendingMessages.sendHint"
  );

  // Returned text goes before any newer text, in the composer or, for a chat
  // that is no longer open, in that chat's own draft.
  function returnText(sessionId: string, returned: ComposedMessage) {
    if (draftGeneration !== getChatDraftGeneration()) return;
    const isOpen =
      mountedRef.current &&
      previousScopeRef.current === editorScope &&
      useChatSessionStore.getState().currentSessionId === sessionId;
    const key =
      draftOwner && !incognitoEnabled
        ? draftKey("chat", `${draftOwner}:${sessionId}`)
        : null;
    if (!isOpen && !key) return;
    const newer: ChatDraft = isOpen
      ? { ...composedRef.current, files: currentMessageFiles }
      : toChatDraft((key && readDraft<StoredChatDraft>(key, "local")) || "");
    const offset = returned.message.length + 2;
    const combined: ComposedMessage = newer.message.trim()
      ? {
          message: `${returned.message}\n\n${newer.message}`,
          mentions: [
            ...returned.mentions,
            ...newer.mentions.map((mention) =>
              mention.index === undefined
                ? mention
                : { ...mention, index: mention.index + offset }
            ),
          ],
        }
      : returned;
    const restoreKey = isOpen ? composerScope : key;
    if (restoreKey) {
      writeDraft(
        restoreKey,
        toStoredChatDraft(combined, newer.files ?? []),
        isChatDraftEmpty,
        "local"
      );
    }
    if (!isOpen) return;
    setMessage(combined.message, combined.mentions);
    setCursorToEnd();
  }

  async function answerQuestion(submitted: ComposedMessage) {
    const sessionId = currentSessionId;
    if (sessionId === null || disabled || answeringRef.current) return;
    answeringRef.current = true;
    stopTTS();
    clearMessage();
    clearChatDraft();
    try {
      if (!(await userText.submit(submitted, {})))
        returnText(sessionId, submitted);
    } finally {
      answeringRef.current = false;
    }
  }

  async function submitPendingMessage(
    delivery: PendingChatMessage["delivery"]
  ) {
    if (!canSubmitPending || !hasPendingInput || disabled || isClassifying)
      return;
    const sessionId = currentSessionId;
    if (sessionId === null) return;
    if (delivery === "interrupt") stopTTS({ manual: true });
    clearMessage();
    clearChatDraft();
    // The named agents start at a turn's first step, so the message waits
    // for a turn of its own.
    if (
      await userText.submit(trimComposedMessage(composed), {
        delivery: namesAgents && delivery === "send" ? "queue" : delivery,
      })
    )
      return;
    returnText(sessionId, composed);
  }

  async function withdrawPendingMessage(index: number, edit: boolean) {
    const pending = queue.messages[index];
    const sessionId = currentSessionId;
    if (
      !pending ||
      sessionId === null ||
      (edit && (composedRef.current.message.trim() || editing))
    )
      return;
    if (edit) setEditWithdrawalSession(sessionId);
    const withdrawn = await queue.withdraw(pending.id);
    if (edit)
      setEditWithdrawalSession((current) =>
        current === sessionId ? null : current
      );
    if (edit && withdrawn) {
      returnText(sessionId, {
        message: withdrawn.message,
        mentions: withdrawn.mentions,
      });
    }
  }

  function interruptWithQueuedMessage(index: number) {
    const pending = queue.messages[index];
    if (!pending || disabled) return;
    stopTTS({ manual: true });
    void queue.interrupt(pending.id);
  }

  const queueNav = useQueuedMessageNavigation({
    messages: queuedMessages,
    inputIsEmpty: !message,
    onRemove: (index) => void withdrawPendingMessage(index, false),
    onEdit: (index) => void withdrawPendingMessage(index, true),
    onSendNow: interruptWithQueuedMessage,
  });

  const handleFileClick = useCallback(
    (file: ProjectFile) => {
      if (!setPresentingDocument) return;

      const documentForViewer: MinimalOnyxDocument = {
        document_id: `project_file__${file.file_id}`,
        semantic_identifier: file.name,
        file_id: file.file_id,
      };

      setPresentingDocument(documentForViewer);
    },
    [setPresentingDocument]
  );

  const handleUploadChange = useCallback(
    async (e: React.ChangeEvent<HTMLInputElement>) => {
      const files = e.target.files;
      if (!files || files.length === 0) return;
      handleFileUpload(Array.from(files));
      e.target.value = "";
    },
    [handleFileUpload]
  );

  // Animate attached files wrapper to its content height so CSS transitions
  // can interpolate between concrete pixel values (0px ↔ Npx).
  const showFiles = !isSearchMode && currentMessageFiles.length > 0;
  useEffect(() => {
    const wrapper = filesWrapperRef.current;
    const content = filesContentRef.current;
    if (!wrapper || !content) return;

    if (showFiles) {
      // The wrapper's own padding (`p-1`), above and below the content.
      const rem = parseFloat(
        getComputedStyle(document.documentElement).fontSize
      );
      wrapper.style.height = `${content.offsetHeight + 2 * 0.25 * rem}px`;
    } else {
      wrapper.style.height = "0px";
    }
  }, [showFiles, currentMessageFiles]);

  function pasteClipboard(data: DataTransfer) {
    const pastedFiles = getPastedFilesIfNoText(data);
    if (pastedFiles.length > 0) {
      handleFileUpload(pastedFiles);
      return;
    }
    const text = data.getData("text/plain");
    if (text) pasteText(text);
  }

  function handlePaste(event: React.ClipboardEvent) {
    if (disabled) return;
    event.preventDefault();
    pasteClipboard(event.clipboardData);
  }

  const handleRemoveMessageFile = useCallback(
    (fileId: string) => {
      cancelUpload(fileId);
      setCurrentMessageFiles((prev) => prev.filter((f) => f.id !== fileId));
    },
    [setCurrentMessageFiles]
  );

  // The list itself belongs to ToolsPopover, which reads it directly; only
  // the loading flag is wanted here, to hold the controls back.
  const { isLoading: sourcesLoading } = useAvailableSources();

  // Bottom controls are hidden until all data is loaded
  const controlsLoading =
    sourcesLoading || !activeAgent || llmManager.isLoadingProviders;
  const handleContentEditableInput = useCallback(
    (event: React.SyntheticEvent<HTMLDivElement>) => {
      handleInput(event);
      mentionPicker.onInput(event);
      agentPicker.onInput(event);
    },
    [handleInput, mentionPicker.onInput, agentPicker.onInput]
  );

  const shouldCompactImages = useMemo(() => {
    return currentMessageFiles.length > 1;
  }, [currentMessageFiles]);

  const chatControls = (
    <div
      {...(isSearchMode ? { inert: true } : {})}
      className={cn(
        // A container, so controls can narrow with the composer, such as
        // beside an open output panel, not only with the window
        "@container/composer-controls relative flex justify-between items-center w-full",
        isSearchMode
          ? "opacity-0 p-0 h-0 overflow-hidden pointer-events-none"
          : "opacity-100 p-1 h-11",
        "transition-all duration-150"
      )}
    >
      <div className="flex flex-row items-center">
        <FilePickerPopover
          onFileClick={handleFileClick}
          onPickRecent={(file: ProjectFile) => {
            if (
              !currentMessageFiles.some(
                (existingFile) => existingFile.file_id === file.file_id
              )
            ) {
              setCurrentMessageFiles((prev) => [...prev, file]);
            }
          }}
          onUnpickRecent={(file: ProjectFile) => {
            setCurrentMessageFiles((prev) =>
              prev.filter(
                (existingFile) => existingFile.file_id !== file.file_id
              )
            );
          }}
          handleUploadChange={handleUploadChange}
          trigger={(open) => (
            <Button
              disabled={disabled}
              icon={SvgPaperclip}
              tooltip={t("appInputBar.attachFilesButton.tooltip")}
              interaction={open ? "hover" : "rest"}
              prominence="tertiary"
            />
          )}
          selectedFileIds={currentMessageFiles.map((f) => f.id)}
        />

        <div
          data-testid="actions-container"
          className={cn(
            "flex flex-row items-center",
            controlsLoading && "invisible"
          )}
        >
          {/* An anonymous user has no actions of their own to manage. */}
          {activeAgent &&
            !user?.is_anonymous_user && (
              // Keyed, so switching agents starts clean rather than carrying
              // the previous agent's open panel and search term across.
              <ToolsPopover
                key={activeAgent.id}
                agent={activeAgent}
                toolConfiguration={toolConfiguration}
                disabled={disabled}
                onPickIntegration={appendIntegrationMention}
              />
            )}
          {onToggleTabReading && (
            <SelectButton
              variant="select-heavy"
              disabled={disabled}
              icon={SvgGlobe}
              onClick={onToggleTabReading}
              state={tabReadingEnabled ? "selected" : "empty"}
            >
              {tabReadingEnabled
                ? currentTabUrl
                  ? (() => {
                      try {
                        return new URL(currentTabUrl).hostname;
                      } catch {
                        return currentTabUrl;
                      }
                    })()
                  : t("appInputBar.tabReadingButton.readingLabel")
                : t("appInputBar.tabReadingButton.readLabel")}
            </SelectButton>
          )}

          {!isSearchMode && !controlsLoading && activeAgent && (
            <IntegrationConnectPrompt
              key={`integration-auth-${activeAgent.id}`}
              agentId={activeAgent.id}
              toolConfiguration={toolConfiguration}
              disabled={disabled}
              onConnectionsClosed={() => inputRef.current?.focus()}
            />
          )}

          <Presence
            show={preferredTool !== null}
            from="start"
            width="fit"
            appear={false}
          >
            {shownPreferredTool && (
              // Another tool takes the place of the first through a swap.
              <Presence.Swap swapKey={shownPreferredTool.id} axis="inline">
                <Disabled disabled={disabled}>
                  <SelectButton
                    variant="select-light"
                    icon={getIconForAction(shownPreferredTool)}
                    onClick={clearPreferredTool}
                    state="selected"
                  >
                    {shownPreferredTool.display_name}
                  </SelectButton>
                </Disabled>
              </Presence.Swap>
            )}
          </Presence>
        </div>
      </div>

      {/* One row, so the hints cannot overlap. */}
      {((hasPendingInput && !canSubmitPending) ||
        questionRefusesFiles ||
        questionRefusesAgents ||
        agentsNeedOneModel) && (
        <Section
          flexDirection="row"
          justifyContent="end"
          width="auto"
          height="fit"
          gap={1}
          padding={1}
          className="min-w-0 flex-1"
        >
          {agentsNeedOneModel && (
            <Text
              font="secondary-body"
              color="text-03"
              maxLines={1}
              overflowTooltip
              data-testid="agents-one-model-hint"
            >
              {t("appInputBar.agentsNeedOneModelHint")}
            </Text>
          )}
          {questionRefusesAgents && (
            <Text
              font="secondary-body"
              color="text-03"
              maxLines={1}
              overflowTooltip
              data-testid="question-agents-hint"
            >
              {t("appInputBar.questionAgentsHint")}
            </Text>
          )}
          {questionRefusesFiles && (
            <Text
              font="secondary-body"
              color="text-03"
              maxLines={1}
              overflowTooltip
              data-testid="question-attachments-hint"
            >
              {t("appInputBar.questionAttachmentsHint")}
            </Text>
          )}
          {hasPendingInput && !canSubmitPending && (
            <Section
              flexDirection="row"
              justifyContent="end"
              width="auto"
              height="fit"
              gap={1}
              data-testid="pending-message-hint"
              role="note"
              aria-label={pendingMessageHint}
              className="min-w-0"
            >
              <Text
                font="secondary-body"
                color="text-03"
                maxLines={1}
                overflowTooltip
              >
                {pendingMessageHint}
              </Text>
            </Section>
          )}
        </Section>
      )}

      <div className="flex flex-row items-center gap-1 min-w-0">
        {/* No gap: the approvals menu sits against the voice button. */}
        <div className="flex flex-row items-center">
          {activeAgent && !controlsLoading && (
            <ChatApprovalModeMenu
              toolConfiguration={toolConfiguration}
              disabled={disabled}
            />
          )}
          {sttEnabled &&
            micBlocked && (
              // The browser never asks again once the user blocks the site, so
              // a click could only fail.
              <Button
                disabled
                icon={SvgMicrophone}
                aria-label={t("microphoneButton.startRecording.ariaLabel")}
                prominence="tertiary"
                tooltip={t("microphoneButton.blocked.tooltip")}
              />
            )}
          {sttEnabled && !micBlocked && (
            <MicrophoneButton
              // The transcript follows the text that was there when
              // recording started, so the tiles in that text keep their
              // places.
              onTranscription={(text) =>
                setMessage(text, composedRef.current.mentions)
              }
              disabled={disabled || chatState === "streaming"}
              autoSend={user?.preferences?.voice_auto_send ?? false}
              autoListen={user?.preferences?.voice_auto_playback ?? false}
              isNewSession={isNewSession}
              chatState={chatState}
              onRecordingChange={handleRecordingChange}
              stopRecordingRef={stopRecordingRef}
              currentMessage={message}
              onRecordingStart={() => {}}
              // Like `setMessage`, keep only the mentions whose `/name`
              // is still in the text.
              onAutoSend={(text) =>
                submitMessage({
                  message: text,
                  mentions: placeMentions(text, composedRef.current.mentions),
                })
              }
              onAudioLevel={setAudioLevel}
            />
          )}
        </div>

        {/* The main button sends the text, so Stop stays here. */}
        {/* The slot opens and closes with the button, and takes the row's
            gap with it: the controls beside it move, and do not jump. */}
        <div
          className={cn(
            "grid transition-[grid-template-columns,margin] duration-200 ease-out motion-reduce:transition-none",
            showStop ? "grid-cols-[1fr]" : "grid-cols-[0fr] -ms-1"
          )}
        >
          <div className="min-w-0 overflow-hidden">
            <Presence show={showStop} from="end" width="fit">
              <Button
                variant="danger"
                prominence="secondary"
                icon={SvgStop}
                aria-label={t("baseInputBar.stopButton.ariaLabel")}
                tooltip={t("baseInputBar.stopButton.ariaLabel")}
                onClick={() => {
                  stopTTS({ manual: true });
                  stopGenerating();
                }}
              />
            </Presence>
          </div>
        </div>
        <Button
          disabled={
            chatState === "cancelling" ||
            (isCheckingCompletion && chatState === "unconfirmed") ||
            ((chatState === "input" || responding) &&
              !canStopGeneration &&
              !isVoicePlaybackControllable &&
              !message &&
              !sendsFilesAlone) ||
            hasPendingFiles ||
            isClassifying ||
            (hasPendingInput && !canSubmitPending) ||
            (questionRefusesFiles && Boolean(message.trim())) ||
            questionRefusesAgents ||
            (agentsNeedOneModel && chatState === "input")
          }
          tooltip={
            chatState === "cancelling"
              ? t("appInputBar.sendButton.stoppingLabel")
              : hasPendingFiles
                ? t("appInputBar.sendButton.processingFilesTooltip")
                : agentsNeedOneModel && chatState === "input"
                  ? t("appInputBar.agentsNeedOneModelHint")
                  : questionRefusesAgents
                    ? t("appInputBar.questionAgentsHint")
                    : questionRefusesFiles
                      ? t("appInputBar.questionAttachmentsHint")
                      : hasPendingInput
                        ? pendingMessageHint
                        : undefined
          }
          aria-label={
            !hasPendingInput
              ? canStopGeneration && !message.trim()
                ? t("baseInputBar.stopButton.ariaLabel")
                : undefined
              : sendDelivery === "interrupt"
                ? t("appInputBar.pendingMessages.interruptLabel")
                : t("baseInputBar.sendButton.sendLabel")
          }
          id="onyx-chat-input-send-button"
          icon={
            isCheckingCompletion && chatState === "unconfirmed"
              ? IconLoader
              : chatState === "unconfirmed"
                ? SvgRefreshCw
                : isClassifying || chatState === "cancelling"
                  ? IconLoader
                  : chatState !== "input" && message.trim()
                    ? SvgArrowUp
                    : canStopGeneration || isVoicePlaybackControllable
                      ? SvgStop
                      : SvgArrowUp
          }
          onClick={() => {
            if (chatState === "unconfirmed") {
              const store = useChatSessionStore.getState();
              const sessionId = store.currentSessionId;
              const session = sessionId
                ? store.sessions.get(sessionId)
                : undefined;
              if (!sessionId || !session || isCheckingCompletion) return;
              setCheckingSessions((pending) => new Set(pending).add(sessionId));
              void settleChatSession({
                sessionId,
                controller: session.abortController,
                errorMessage: tReadiness("checkFailed"),
                mode: "recovery",
              }).finally(() =>
                setCheckingSessions((pending) => {
                  const remaining = new Set(pending);
                  remaining.delete(sessionId);
                  return remaining;
                })
              );
              return;
            }
            const canSubmitNormally = chatState === "input";
            if (questionWaits && !editing && message.trim()) {
              submitMessage(composed);
            } else if (!canSubmitNormally && message.trim()) {
              void submitPendingMessage(sendDelivery);
            } else if (canStopGeneration) {
              stopTTS({ manual: true });
              stopGenerating();
            } else if (isVoicePlaybackControllable) {
              stopTTS({ manual: true });
            } else if (message || sendsFilesAlone) {
              submitMessage(composed);
            }
          }}
        >
          {chatState === "cancelling"
            ? t("appInputBar.sendButton.stoppingLabel")
            : chatState === "unconfirmed"
              ? t("appInputBar.sendButton.reloadLabel")
              : undefined}
        </Button>
      </div>
    </div>
  );

  return (
    <>
      {/* The microphone, under the model row and above the composer, at its
          full width. Presence plays the entry and the exit. */}
      <Presence
        show={isRecording && !isTTSActuallySpeaking && !isVoicePlaybackActive}
        grow
      >
        <div className="pb-1.5">
          <Waveform variant="recording" isActive audioLevel={audioLevel} />
        </div>
      </Presence>
      <QueuedMessageBar
        messages={queuedMessages}
        highlightedId={queueNav.highlightedId}
        onDiscard={(index) => void withdrawPendingMessage(index, false)}
        onEdit={(index) => void withdrawPendingMessage(index, true)}
        onSendNow={interruptWithQueuedMessage}
        disabled={queue.busy || disabled}
        canEdit={!message.trim() && !editing}
      />
      <Presence show={editing !== null} grow>
        <EditMessageBanner
          onCancel={() => {
            // The banner stays through its exit, after the edit has ended.
            if (editing) endEdit(editing.stash);
          }}
        />
      </Presence>
      <Presence show={queue.error !== null} grow>
        <MessageCard
          variant="error"
          outerPadding={1}
          innerPadding={1}
          title={shownQueueError}
        />
      </Presence>
      {/* Holds the set-up button over the locked bar. The button is not in
        the bar: the bar's content is inert and blurred. */}
      <div className="relative w-full">
        <Disabled
          disabled={disabled}
          tooltip={lockReason}
          tooltipHidden={!lockedTooltip && !noModels && !readOnly}
          tooltipSide="top"
          tooltipAlign="follow"
        >
          <div
            ref={containerRef}
            id="onyx-chat-input"
            // A locked composer shows as usual, but nothing in it takes the
            // pointer, focus or keys.
            {...(disabled ? { inert: true } : {})}
            data-locked={disabled || undefined}
            data-chat-state={chatState}
            data-accepts-send={acceptsSend}
            className={cn(
              // The bar does not clip its content: the remove control of an
              // attachment goes out of the bar's corner. The text row clips
              // itself.
              "relative w-full flex flex-col shadow-box-01 bg-background-neutral-00 rounded-16",
              // Locked: the bar's content blurs inside the bar's own rounded
              // box, which keeps its edge and shadow.
              disabled && "isolate overflow-hidden *:blur-xs"
              // # Note (from @raunakab):
              //
              // `shadow-box-01` extends ~14px below the element (2px offset + 12px blur).
              // Because the content area in `Root` (app-layouts.tsx) uses `overflow-auto`,
              // shadows that exceed the container bounds are clipped.
              //
              // The 14px breathing room is applied externally by spacer divs in
              // `ChatShell` (above and below the AppInputBar), which also moves the
              // bar smoothly between the search and chat layouts.
            )}
          >
            <div
              ref={filesWrapperRef}
              {...(!showFiles ? { inert: true } : {})}
              className={cn(
                "transition-all duration-150",
                // 0.25rem of padding and a card's 0.75rem radius make the
                // bar's 1rem radius, so the corners are concentric, as at
                // the buttons below.
                showFiles
                  ? "opacity-100 p-1"
                  : "opacity-0 p-0 overflow-hidden pointer-events-none"
              )}
            >
              <div ref={filesContentRef} className="flex flex-wrap gap-1">
                {currentMessageFiles.map((file) => (
                  <FileCard
                    key={file.id}
                    file={file}
                    removeFile={handleRemoveMessageFile}
                    removableWhileUploading
                    // With no viewer, a card is not a control.
                    onFileClick={
                      setPresentingDocument ? handleFileClick : undefined
                    }
                    compactImages={shouldCompactImages}
                  />
                ))}
              </div>
            </div>

            <div
              className={cn(
                "flex flex-row items-center w-full overflow-hidden",
                // The scroll shadow of the input is a rectangle. At the top of
                // the bar, the row has the bar's corners.
                !showFiles && "rounded-t-16"
              )}
            >
              {/* The padding scrolls with the text, so a long message runs to
                the edge of the bar and fades there. */}
              <ShadowDiv
                scrollContainerRef={inputWrapperRef}
                variant={{ top: "shadow", bottom: "mask" }}
                shadowHeight={4}
                containerClassName={cn(
                  "flex-1 min-w-0 transition-[margin] duration-150",
                  // The chat bar has controls under the text, so the text has
                  // 0.75rem above it and 0.5rem below. The search bar has
                  // nothing under the text: 0.25rem of the top padding goes
                  // under the row's edge, which leaves 0.5rem at each side.
                  // The input sets its height from its padding, so the
                  // padding itself stays.
                  isSearchMode && "-mt-1"
                )}
                className="relative px-3.5 pb-2 pt-3 flex h-11"
                style={{
                  scrollbarWidth: "thin",
                  scrollbarColor: "var(--border-02) transparent",
                }}
              >
                <div
                  ref={inputRef}
                  id="onyx-chat-input-textbox"
                  role="textbox"
                  aria-label={t("appInputBar.input.ariaLabel")}
                  contentEditable={!disabled && !withdrawingForEdit}
                  // Direction follows what the user types. While empty
                  // it follows the placeholder so its punctuation sits
                  // on the correct side in every locale.
                  dir={
                    message
                      ? "auto"
                      : (firstStrongTextDir(activePlaceholder) ?? "auto")
                  }
                  suppressContentEditableWarning
                  onPaste={handlePaste}
                  onCopy={handleCopy}
                  onCut={handleCut}
                  onMouseDown={handleTileMouseDown}
                  onClick={handleTileClick}
                  onFocus={chatSkills.onInputFocus}
                  onBlur={() => queueNav.setHighlightedId(null)}
                  onInput={handleContentEditableInput}
                  onCompositionStart={handleCompositionStart}
                  onCompositionEnd={handleCompositionEnd}
                  className="w-full min-h-full h-fit outline-hidden bg-transparent whitespace-pre-wrap wrap-break-word"
                  tabIndex={disabled ? -1 : 0}
                  aria-multiline={true}
                  aria-disabled={disabled}
                  aria-placeholder={activePlaceholder}
                  data-placeholder={activePlaceholder}
                  data-empty={!message ? "" : undefined}
                  onKeyDown={(event) => {
                    // Backspace in an empty new chat (no text, no files)
                    // stops the chosen agent, as the greeting's stop control
                    // does. It runs before the tile guard, which takes
                    // Backspace at the start. A new chat has no queued
                    // messages to delete.
                    if (
                      event.key === "Backspace" &&
                      !event.nativeEvent.isComposing &&
                      !message &&
                      currentMessageFiles.length === 0 &&
                      !pickerOpen &&
                      chipKey !== null &&
                      chipAgent
                    ) {
                      event.preventDefault();
                      stopAgentChip(chipKey);
                      return;
                    }
                    if (handleInputNavKeys(event, queueNav, handleTileKeyDown))
                      return;
                    if (
                      !pickerOpen &&
                      !editing &&
                      composerHistory.handleKeyDown(event)
                    )
                      return;

                    if (
                      event.key === "Escape" &&
                      editing &&
                      !pickerOpen &&
                      !event.nativeEvent.isComposing
                    ) {
                      event.preventDefault();
                      endEdit(editing.stash);
                      return;
                    }

                    // Enter to submit or queue (Shift+Enter falls through
                    // to browser default: inserts <br>).
                    if (
                      event.key === "Enter" &&
                      !pickerOpen &&
                      !event.shiftKey &&
                      !event.nativeEvent.isComposing
                    ) {
                      event.preventDefault();
                      if (questionWaits && !editing) {
                        submitMessage(composed);
                      } else if (chatState === "input") {
                        if ((message || sendsFilesAlone) && acceptsSend) {
                          submitMessage(composed);
                        }
                      } else if (canSubmitPending) {
                        void submitPendingMessage(
                          event.ctrlKey || event.metaKey
                            ? "queue"
                            : sendDelivery
                        );
                      }
                    }
                  }}
                />
                <TaskBoxes
                  boxes={taskBoxes}
                  onToggle={toggleTask}
                  disabled={disabled}
                />
              </ShadowDiv>

              {isSearchMode && (
                <Section flexDirection="row" width="fit" gap={0}>
                  <Button
                    disabled={!message || isClassifying}
                    icon={SvgX}
                    onClick={() => clearMessage()}
                    prominence="tertiary"
                  />
                  <Button
                    disabled={
                      !message ||
                      isClassifying ||
                      hasPendingFiles ||
                      chatState === "cancelling" ||
                      chatState === "unconfirmed"
                    }
                    id="onyx-chat-input-send-button"
                    icon={isClassifying ? IconLoader : SvgSearch}
                    onClick={() => {
                      if (chatState == "streaming") {
                        stopGenerating();
                      } else if (message) {
                        submitMessage(composed);
                      }
                    }}
                    prominence="tertiary"
                  />
                  <Spacer orientation="horizontal" rem={0.25} />
                </Section>
              )}
            </div>

            {chatControls}

            {namesAgents && (
              <AgentTileAvatars rootRef={inputRef} mentions={mentions} />
            )}
            <PasteTiles
              tiles={pasteTiles}
              openTile={tilePopover?.tile ?? null}
              onRemove={removeTile}
              onTextChange={updateTileText}
              onExpand={expandTile}
              onDismiss={dismissTilePopover}
              disabled={disabled}
            />
            <EntryPickerPopover
              open={mentionPicker.open}
              anchorRect={mentionPicker.anchorRect}
              query={mentionPicker.query}
              sections={mentionPicker.sections}
              onSelect={mentionPicker.onSelect}
              onEscape={mentionPicker.onEscape}
              onDismiss={mentionPicker.reset}
              trigger={MENTION_TRIGGER}
              onManageSkills={() => navigation.go(customizeTabHref("skills"))}
            />
            <EntryPickerPopover
              open={agentPicker.open}
              anchorRect={agentPicker.anchorRect}
              query={agentPicker.query}
              sections={agentPicker.sections}
              onSelect={agentPicker.onSelect}
              onEscape={agentPicker.onEscape}
              onDismiss={agentPicker.reset}
              trigger={AGENT_TRIGGER}
            />
          </div>
        </Disabled>
        {/* The same as a shared chat's way to a new session
          (`SharedAppPage`): only the button takes the pointer, so the bar's
          tooltip shows around it. */}
        {offersSetUp && (
          <div className="absolute inset-0 pointer-events-none">
            <Section flexDirection="row" gap={2} padding={2} wrap>
              <Section width="fit" height="fit" className="pointer-events-auto">
                {managesModels ? (
                  <Button
                    prominence="secondary"
                    icon={ADMIN_ROUTES.AI_PROVIDERS.icon}
                    href={ADMIN_ROUTES.AI_PROVIDERS.path}
                  >
                    {t("appInputBar.setUpProvider.label")}
                  </Button>
                ) : (
                  <Button
                    prominence="secondary"
                    icon={ADMIN_ROUTES.AI_PROVIDERS.icon}
                    disabled
                    tooltip={noModelsTooltip("chat")}
                  >
                    {t("appInputBar.setUpProvider.label")}
                  </Button>
                )}
              </Section>
            </Section>
          </div>
        )}
      </div>
      {incognitoEnabled && (
        <Section
          flexDirection="column"
          alignItems="center"
          height="fit"
          gap={0.125}
          padding={[3, 0, 0, 0]}
          className="text-center"
        >
          <Text font="secondary-body" color="text-02">
            {t("appInputBar.incognitoNotice.text")}
          </Text>
          <Text font="secondary-body" color="text-02">
            {t("appInputBar.incognitoPolicyNotice.text")}
          </Text>
        </Section>
      )}
    </>
  );
});
AppInputBar.displayName = "AppInputBar";

export default AppInputBar;
