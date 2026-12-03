"use client";

import React, { RefObject, useState, useCallback, useMemo } from "react";
import { useTranslations } from "next-intl";
import { Packet, StreamingCitation } from "@/app/app/services/streamingModels";
import { FeedbackType, Message } from "@/app/app/types";
import { OnyxDocument } from "@/lib/search/types";
import { TooltipGroup } from "@/components/tooltip/CustomTooltip";
import {
  useChatSessionStore,
  useCurrentMessageTree,
  useSourcesShown,
  useSelectedNodeForDocDisplay,
} from "@/app/app/stores/useChatSessionStore";
import {
  RIGHT_PANEL_SOURCES_TAB,
  type ChatRightPanelAction,
} from "@/lib/chat/rightPanel";
import { messageModelName } from "@/lib/timeline/chat/message/multiModel";
import { useDistinctModelsUsed } from "@/lib/multiModel/hooks";
import { convertMarkdownTablesToTsv } from "@/lib/timeline/chat/message/copyingUtils";
import { getTextContent } from "@/app/app/services/packetUtils";
import { removeThinkingTokens } from "@/app/app/services/thinkingTokens";
import MessageSwitcher from "@/lib/timeline/chat/message/MessageSwitcher";
import { useIncognitoOptional } from "@/providers/IncognitoProvider";
import { documentIcon } from "@/refresh-components/WebResultIcon";
import { panelContentDomId } from "@/sections/output-panel/PanelTabStrip";
import { CopyButton, SelectButton } from "@opal/components";
import ModelSelector from "@/sections/model-selector/ModelSelector";
import { SvgRefreshCw, SvgThumbsDown, SvgThumbsUp } from "@opal/icons";
import { LlmManager } from "@/lib/hooks";
import { RegenerationFactory } from "@/lib/timeline/chat/message/messageComponents/AgentMessage";
import useFeedbackController from "@/hooks/useFeedbackController";
import { useCreateModal } from "@opal/components";
import FeedbackModal, {
  FeedbackModalProps,
} from "@/sections/modals/FeedbackModal";
import TTSButton from "@/lib/timeline/chat/message/messageComponents/TTSButton";
import { useVoiceMode } from "@/providers/VoiceModeProvider";
import { useVoiceStatus } from "@/hooks/useVoiceStatus";
import { findModelConfigId } from "@/lib/languageModels/options";
import { getModelIcon } from "@/lib/languageModels/utils";
import { Section } from "@opal/layouts";

interface SourcesButtonProps {
  citations: StreamingCitation[];
  documentMap: Map<string, OnyxDocument>;
  nodeId: number;
  selectedMessageForDocDisplay: number | null;
  sourcesPanelVisible: boolean;
  updateCurrentRightPanel: (action: ChatRightPanelAction) => void;
  updateCurrentSelectedNodeForDocDisplay: (nodeId: number | null) => void;
}

// Opens the answer's sources in the right panel, and closes them there
const SourcesButton = React.memo(function SourcesButton({
  citations,
  documentMap,
  nodeId,
  selectedMessageForDocDisplay,
  sourcesPanelVisible,
  updateCurrentRightPanel,
  updateCurrentSelectedNodeForDocDisplay,
}: SourcesButtonProps) {
  const t = useTranslations("chat.messages");
  // The first cited document's icon, else the first found document's
  const lead =
    citations
      .map((citation) => documentMap.get(citation.document_id))
      .find((document) => document !== undefined) ??
    documentMap.values().next().value;
  const shown = selectedMessageForDocDisplay === nodeId && sourcesPanelVisible;

  const handleSourceClick = useCallback(() => {
    // Closing keeps the answer selected, so opening it again keeps its filters
    if (shown) {
      updateCurrentRightPanel({ type: "hideSources" });
    } else {
      // Another answer's sources start without the last answer's filters
      if (selectedMessageForDocDisplay !== nodeId)
        updateCurrentRightPanel({ type: "resetSourcesFilters" });
      updateCurrentSelectedNodeForDocDisplay(nodeId);
      updateCurrentRightPanel({
        type: "showTab",
        tabId: RIGHT_PANEL_SOURCES_TAB,
      });
    }
  }, [
    nodeId,
    shown,
    selectedMessageForDocDisplay,
    updateCurrentRightPanel,
    updateCurrentSelectedNodeForDocDisplay,
  ]);

  if (!lead) return null;

  return (
    <SelectButton
      size="xs"
      icon={documentIcon(lead)}
      aria-expanded={shown}
      aria-controls={
        shown ? panelContentDomId(RIGHT_PANEL_SOURCES_TAB) : undefined
      }
      onClick={handleSourceClick}
    >
      {t("toolbar.sourcesTag.label")}
    </SelectButton>
  );
});

export interface MessageToolbarProps {
  // Message identification
  nodeId: number;
  messageId?: number;

  // Message switching
  includeMessageSwitcher: boolean;
  currentMessageInd: number | null | undefined;
  otherMessagesCanSwitchTo?: number[];
  getPreviousMessage: () => number | undefined;
  getNextMessage: () => number | undefined;
  onMessageSelection?: (nodeId: number) => void;

  // Copy functionality
  rawPackets: Packet[];
  answerRefs: RefObject<(HTMLDivElement | null)[]>;

  // Feedback
  currentFeedback?: FeedbackType | null;

  // Regeneration
  onRegenerate?: RegenerationFactory;
  parentMessage?: Message | null;
  llmManager: LlmManager | null;
  currentModelName?: string;
  /** Provider slug for `currentModelName`, used to resolve the model icon in
   * the read-only footer chip shown when there's no `llmManager`. */
  currentModelProvider?: string;

  // Citations
  citations: StreamingCitation[];
  documentMap: Map<string, OnyxDocument>;
}

export default function MessageToolbar({
  nodeId,
  messageId,
  includeMessageSwitcher,
  currentMessageInd,
  otherMessagesCanSwitchTo,
  getPreviousMessage,
  getNextMessage,
  onMessageSelection,
  rawPackets,
  answerRefs,
  currentFeedback,
  onRegenerate,
  parentMessage,
  llmManager,
  currentModelName,
  currentModelProvider,
  citations,
  documentMap,
}: MessageToolbarProps) {
  const t = useTranslations("chat.messages");
  // The message's own model. chatState carries the globally selected model,
  // so per-response attribution must come from the message node itself.
  const messageTree = useCurrentMessageTree();
  const ownModelName = useMemo(() => {
    const msg = messageTree?.get(nodeId);
    return msg ? (messageModelName(msg) ?? undefined) : undefined;
  }, [messageTree, nodeId]);
  const distinctModelsUsed = useDistinctModelsUsed();
  // A follow-up to agent results has no prompt to regenerate from.
  const isFollowUp = parentMessage?.type === "agent_results";
  const readOnlyModelName = !llmManager
    ? currentModelName
    : isFollowUp
      ? (ownModelName ?? currentModelName)
      : undefined;

  // Incognito responses take no feedback: votes would persist reviewable
  // signal tied to a chat hidden from the owner's surfaces. The session's
  // pinned flag keeps suppression on while exit clears the live toggle.
  const sessionIncognito = useChatSessionStore(
    (state) =>
      state.sessions.get(state.currentSessionId || "")?.incognito ?? false
  );
  const incognitoEnabled =
    (useIncognitoOptional()?.incognitoEnabled ?? false) || sessionIncognito;
  // Document sidebar state - managed internally to reduce prop drilling
  const sourcesPanelVisible = useSourcesShown();
  const selectedMessageForDocDisplay = useSelectedNodeForDocDisplay();
  const updateCurrentRightPanel = useChatSessionStore(
    (state) => state.updateCurrentRightPanel
  );
  const updateCurrentSelectedNodeForDocDisplay = useChatSessionStore(
    (state) => state.updateCurrentSelectedNodeForDocDisplay
  );

  // Voice mode - hide toolbar during TTS playback for this message
  const { isTTSPlaying, activeMessageNodeId, isAwaitingAutoPlaybackStart } =
    useVoiceMode();
  const { ttsEnabled } = useVoiceStatus();
  const isTTSActiveForThisMessage =
    (isTTSPlaying || isAwaitingAutoPlaybackStart) &&
    activeMessageNodeId === nodeId;

  // Feedback modal state and handlers
  const { handleFeedbackChange } = useFeedbackController();
  const modal = useCreateModal();
  const [feedbackModalProps, setFeedbackModalProps] =
    useState<FeedbackModalProps | null>(null);

  // Helper to check if feedback button should be in transient state
  const isFeedbackTransient = useCallback(
    (feedbackType: "like" | "dislike") => {
      const hasCurrentFeedback = currentFeedback === feedbackType;
      if (!modal.isOpen) return hasCurrentFeedback;

      const isModalForThisFeedback =
        feedbackModalProps?.feedbackType === feedbackType;
      const isModalForThisMessage = feedbackModalProps?.messageId === messageId;

      return (
        hasCurrentFeedback || (isModalForThisFeedback && isModalForThisMessage)
      );
    },
    [currentFeedback, modal.isOpen, feedbackModalProps, messageId]
  );

  // Handler for feedback button clicks with toggle logic
  const handleFeedbackClick = useCallback(
    async (clickedFeedback: "like" | "dislike") => {
      if (!messageId) {
        console.error("Cannot provide feedback - message has no messageId");
        return;
      }

      // Toggle logic
      if (currentFeedback === clickedFeedback) {
        // Clicking same button - remove feedback
        await handleFeedbackChange(messageId, null);
      }

      // Clicking like (will automatically clear dislike if it was active).
      // Open modal for positive feedback.
      else if (clickedFeedback === "like") {
        setFeedbackModalProps({
          feedbackType: "like",
          messageId,
        });
        modal.toggle(true);
      }

      // Clicking dislike (will automatically clear like if it was active).
      // Always open modal for dislike.
      else {
        setFeedbackModalProps({
          feedbackType: "dislike",
          messageId,
        });
        modal.toggle(true);
      }
    },
    [messageId, currentFeedback, handleFeedbackChange, modal]
  );

  // Hide toolbar while TTS is playing for this message
  if (isTTSActiveForThisMessage) {
    return null;
  }

  return (
    <>
      <modal.Provider>
        <FeedbackModal {...feedbackModalProps!} />
      </modal.Provider>

      <TooltipGroup>
        <Section
          data-testid="AgentMessage/toolbar"
          flexDirection="row"
          justifyContent="start"
          alignItems="center"
          width="auto"
          height="fit"
          wrap
          gap={0.5}
        >
          {includeMessageSwitcher && (
            <div>
              <MessageSwitcher
                currentPage={(currentMessageInd ?? 0) + 1}
                totalPages={otherMessagesCanSwitchTo?.length || 0}
                handlePrevious={() => {
                  const prevMessage = getPreviousMessage();
                  if (prevMessage !== undefined && onMessageSelection) {
                    onMessageSelection(prevMessage);
                  }
                }}
                handleNext={() => {
                  const nextMessage = getNextMessage();
                  if (nextMessage !== undefined && onMessageSelection) {
                    onMessageSelection(nextMessage);
                  }
                }}
              />
            </div>
          )}

          <CopyButton
            getCopyText={() =>
              convertMarkdownTablesToTsv(
                removeThinkingTokens(getTextContent(rawPackets)) as string
              )
            }
            getHtmlContent={() =>
              answerRefs.current
                .map((element) => element?.innerHTML || "")
                .join("\n")
            }
            size="xs"
            data-testid="AgentMessage/copy-button"
          />
          {!incognitoEnabled && (
            <>
              <SelectButton
                icon={SvgThumbsUp}
                onClick={() => handleFeedbackClick("like")}
                variant="select-light"
                state={isFeedbackTransient("like") ? "selected" : "empty"}
                tooltip={
                  currentFeedback === "like"
                    ? t("toolbar.likeButton.removeTooltip")
                    : t("toolbar.likeButton.tooltip")
                }
                size="xs"
                data-testid="AgentMessage/like-button"
              />
              <SelectButton
                icon={SvgThumbsDown}
                onClick={() => handleFeedbackClick("dislike")}
                variant="select-light"
                state={isFeedbackTransient("dislike") ? "selected" : "empty"}
                tooltip={
                  currentFeedback === "dislike"
                    ? t("toolbar.dislikeButton.removeTooltip")
                    : t("toolbar.dislikeButton.tooltip")
                }
                size="xs"
                data-testid="AgentMessage/dislike-button"
              />
            </>
          )}
          {ttsEnabled && (
            <TTSButton
              text={removeThinkingTokens(getTextContent(rawPackets)) as string}
            />
          )}

          {/* Read-only model label where the regenerate selector is not
                available, so the answer still shows which model answered. */}
          {readOnlyModelName && (
            <SelectButton
              chevron
              disabled
              size="xs"
              icon={getModelIcon(currentModelProvider ?? "", readOnlyModelName)}
            >
              {readOnlyModelName}
            </SelectButton>
          )}

          {onRegenerate &&
            messageId !== undefined &&
            parentMessage &&
            !isFollowUp &&
            llmManager && (
              <div data-testid="AgentMessage/regenerate">
                <ModelSelector
                  providerOptions={llmManager.llmProviders}
                  modelPaging={llmManager.modelPaging}
                  value={
                    // The response's model may live under a different
                    // provider than the global selection, so resolve it
                    // across all providers, by raw or display name.
                    ownModelName
                      ? (llmManager.llmProviders
                          ?.flatMap((p) => p.model_configurations)
                          .find(
                            (m) =>
                              m.name === ownModelName ||
                              m.effectiveDisplayName === ownModelName
                          )?.id ?? null)
                      : findModelConfigId(
                          llmManager.llmProviders,
                          llmManager.currentLlm.provider,
                          currentModelName ?? llmManager.currentLlm.modelName
                        )
                  }
                  renderTrigger={() => {
                    const rawName =
                      ownModelName ??
                      currentModelName ??
                      llmManager!.currentLlm.modelName;
                    const mc = llmManager!.llmProviders
                      ?.flatMap((p) => p.model_configurations)
                      .find(
                        (m) =>
                          m.name === rawName ||
                          m.effectiveDisplayName === rawName
                      );
                    const displayName = mc?.effectiveDisplayName ?? rawName;
                    return (
                      <SelectButton
                        chevron
                        size="xs"
                        icon={SvgRefreshCw}
                        tooltip={t("toolbar.regenerateButton.tooltip")}
                        foldable={distinctModelsUsed <= 1}
                      >
                        {displayName}
                      </SelectButton>
                    );
                  }}
                  onChange={(opt) => {
                    const regenerator = onRegenerate({
                      messageId,
                      parentMessage,
                    });
                    regenerator({
                      name: opt.name,
                      provider: opt.provider,
                      modelName: opt.modelName,
                    });
                  }}
                  temperatureManager={llmManager}
                  reasoningManager={llmManager}
                />
              </div>
            )}

          {nodeId && (citations.length > 0 || documentMap.size > 0) && (
            <SourcesButton
              citations={citations}
              documentMap={documentMap}
              nodeId={nodeId}
              selectedMessageForDocDisplay={selectedMessageForDocDisplay}
              sourcesPanelVisible={sourcesPanelVisible}
              updateCurrentRightPanel={updateCurrentRightPanel}
              updateCurrentSelectedNodeForDocDisplay={
                updateCurrentSelectedNodeForDocDisplay
              }
            />
          )}
        </Section>
      </TooltipGroup>
    </>
  );
}
