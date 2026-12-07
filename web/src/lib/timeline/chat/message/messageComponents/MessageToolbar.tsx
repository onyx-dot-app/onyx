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
  const lead =
    citations
      .map((citation) => documentMap.get(citation.document_id))
      .find((document) => document !== undefined) ??
    documentMap.values().next().value;
  const shown = selectedMessageForDocDisplay === nodeId && sourcesPanelVisible;

  const handleSourceClick = useCallback(() => {
    if (shown) {
      updateCurrentRightPanel({ type: "hideSources" });
    } else {
      updateCurrentSelectedNodeForDocDisplay(nodeId);
      updateCurrentRightPanel({
        type: "showTab",
        tabId: RIGHT_PANEL_SOURCES_TAB,
      });
    }
  }, [
    nodeId,
    shown,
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
  nodeId: number;
  messageId?: number;

  includeMessageSwitcher: boolean;
  currentMessageInd: number | null | undefined;
  otherMessagesCanSwitchTo?: number[];
  getPreviousMessage: () => number | undefined;
  getNextMessage: () => number | undefined;
  onMessageSelection?: (nodeId: number) => void;

  rawPackets: Packet[];
  answerRefs: RefObject<(HTMLDivElement | null)[]>;

  currentFeedback?: FeedbackType | null;

  onRegenerate?: RegenerationFactory;
  parentMessage?: Message | null;
  llmManager: LlmManager | null;
  currentModelName?: string;
  /** Provider slug for `currentModelName`, used to resolve the model icon in
   * the read-only footer chip shown when there's no `llmManager`. */
  currentModelProvider?: string;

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
  const sourcesPanelVisible = useSourcesShown();
  const selectedMessageForDocDisplay = useSelectedNodeForDocDisplay();
  const updateCurrentRightPanel = useChatSessionStore(
    (state) => state.updateCurrentRightPanel
  );
  const updateCurrentSelectedNodeForDocDisplay = useChatSessionStore(
    (state) => state.updateCurrentSelectedNodeForDocDisplay
  );

  const { isTTSPlaying, activeMessageNodeId, isAwaitingAutoPlaybackStart } =
    useVoiceMode();
  const { ttsEnabled } = useVoiceStatus();
  const isTTSActiveForThisMessage =
    (isTTSPlaying || isAwaitingAutoPlaybackStart) &&
    activeMessageNodeId === nodeId;

  const { handleFeedbackChange } = useFeedbackController();
  const modal = useCreateModal();
  const [feedbackModalProps, setFeedbackModalProps] =
    useState<FeedbackModalProps | null>(null);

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

  const handleFeedbackClick = useCallback(
    async (clickedFeedback: "like" | "dislike") => {
      if (!messageId) {
        console.error("Cannot provide feedback - message has no messageId");
        return;
      }

      if (currentFeedback === clickedFeedback) {
        await handleFeedbackChange(messageId, null);
      } else if (clickedFeedback === "like") {
        setFeedbackModalProps({
          feedbackType: "like",
          messageId,
        });
        modal.toggle(true);
      } else {
        setFeedbackModalProps({
          feedbackType: "dislike",
          messageId,
        });
        modal.toggle(true);
      }
    },
    [messageId, currentFeedback, handleFeedbackChange, modal]
  );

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
        </Section>
      </TooltipGroup>
    </>
  );
}
