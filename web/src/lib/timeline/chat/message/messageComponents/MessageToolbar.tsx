"use client";

import { type ReactNode, useState, useCallback, useMemo } from "react";
import { useTranslations } from "next-intl";
import { FeedbackType, Message } from "@/app/app/types";
import { TooltipGroup } from "@/components/tooltip/CustomTooltip";
import {
  useChatSessionStore,
  useCurrentMessageTree,
} from "@/app/app/stores/useChatSessionStore";
import { messageModelName } from "@/lib/timeline/chat/message/multiModel";
import MessageSwitcher from "@/lib/timeline/chat/message/MessageSwitcher";
import { useIncognitoOptional } from "@/providers/IncognitoProvider";
import { Button, CopyButton, SelectButton } from "@opal/components";
import { SvgRefreshCw, SvgThumbsDown, SvgThumbsUp } from "@opal/icons";
import { LlmManager } from "@/lib/hooks";
import { RegenerationFactory } from "@/lib/timeline/chat/message/messageComponents/AgentMessage";
import useFeedbackController from "@/hooks/useFeedbackController";
import { useCreateModal } from "@opal/components";
import FeedbackModal, {
  FeedbackModalProps,
} from "@/sections/modals/FeedbackModal";
import TTSButton from "@/lib/timeline/chat/message/messageComponents/TTSButton";
import { useVoiceStatus } from "@/hooks/useVoiceStatus";
import { useIsSharedChat } from "@/lib/chat/hooks";
import { getModelIcon } from "@/lib/languageModels/utils";
import { Section } from "@opal/layouts";

export interface MessageToolbarProps {
  nodeId: number;
  messageId?: number;

  includeMessageSwitcher: boolean;
  currentMessageInd: number | null | undefined;
  otherMessagesCanSwitchTo?: number[];
  getPreviousMessage: () => number | undefined;
  getNextMessage: () => number | undefined;
  onMessageSelection?: (nodeId: number) => void;

  getCopyContent: () => { text: string; html: string };
  getSpokenText: () => string;
  /** Show only the switch between versions: the answer has no content. */
  navigationOnly?: boolean;
  /** Called with the feedback once the server saves it, for an answer that
   * the chat's message tree does not hold, such as a named agent's. */
  onFeedbackSaved?: (feedback: FeedbackType | null) => void;
  /** Controls after the toolbar's own, such as a link to an agent's work. */
  trailing?: ReactNode;

  currentFeedback?: FeedbackType | null;

  onRegenerate?: RegenerationFactory;
  parentMessage?: Message | null;
  llmManager: LlmManager | null;
  currentModelName?: string;
  /** Provider slug for `currentModelName`, used to resolve the model icon in
   * the read-only footer chip shown when there's no `llmManager`. */
  currentModelProvider?: string;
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
  getCopyContent,
  getSpokenText,
  navigationOnly = false,
  onFeedbackSaved,
  trailing,
  currentFeedback,
  onRegenerate,
  parentMessage,
  llmManager,
  currentModelName,
  currentModelProvider,
}: MessageToolbarProps) {
  const t = useTranslations("chat.messages");
  // The message's own model. chatState carries the globally selected model,
  // so per-response attribution must come from the message node itself.
  const messageTree = useCurrentMessageTree();
  const ownModelName = useMemo(() => {
    const msg = messageTree?.get(nodeId);
    return msg ? (messageModelName(msg) ?? undefined) : undefined;
  }, [messageTree, nodeId]);
  const isFollowUp = parentMessage?.type === "agent_results";
  // Only the owner rates, regenerates and picks the model of a shared chat.
  const shared = useIsSharedChat();
  const readOnlyModelName =
    shared || !llmManager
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
  // A subagent's view has no LLM manager and takes no feedback either.
  const showFeedback = !incognitoEnabled && !shared && llmManager !== null;

  const { ttsEnabled } = useVoiceStatus();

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
        if (await handleFeedbackChange(messageId, null))
          onFeedbackSaved?.(null);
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

  return (
    <>
      <modal.Provider>
        <FeedbackModal {...feedbackModalProps!} onSaved={onFeedbackSaved} />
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

          {!navigationOnly && (
            <>
              <CopyButton
                getCopyContent={getCopyContent}
                size="md"
                data-testid="AgentMessage/copy-button"
              />
              {showFeedback && (
                <>
                  <SelectButton
                    icon={SvgThumbsUp}
                    aria-label={t("toolbar.likeButton.tooltip")}
                    aria-pressed={currentFeedback === "like"}
                    onClick={() => handleFeedbackClick("like")}
                    variant="select-light"
                    state={isFeedbackTransient("like") ? "selected" : "empty"}
                    tooltip={
                      currentFeedback === "like"
                        ? t("toolbar.likeButton.removeTooltip")
                        : t("toolbar.likeButton.tooltip")
                    }
                    size="md"
                    data-testid="AgentMessage/like-button"
                  />
                  <SelectButton
                    icon={SvgThumbsDown}
                    aria-label={t("toolbar.dislikeButton.tooltip")}
                    aria-pressed={currentFeedback === "dislike"}
                    onClick={() => handleFeedbackClick("dislike")}
                    variant="select-light"
                    state={
                      isFeedbackTransient("dislike") ? "selected" : "empty"
                    }
                    tooltip={
                      currentFeedback === "dislike"
                        ? t("toolbar.dislikeButton.removeTooltip")
                        : t("toolbar.dislikeButton.tooltip")
                    }
                    size="md"
                    data-testid="AgentMessage/dislike-button"
                  />
                </>
              )}
              {ttsEnabled && <TTSButton getText={getSpokenText} />}

              {/* A read-only model label where regenerate is unavailable. */}
              {readOnlyModelName && (
                <SelectButton
                  variant="select-heavy"
                  chevron
                  disabled
                  size="md"
                  labelFont="secondary-action"
                  labelColor="text-03"
                  icon={getModelIcon(
                    currentModelProvider ?? "",
                    readOnlyModelName
                  )}
                >
                  {readOnlyModelName}
                </SelectButton>
              )}
              {onRegenerate &&
                messageId !== undefined &&
                parentMessage &&
                !isFollowUp &&
                !shared &&
                llmManager && (
                  <Button
                    prominence="tertiary"
                    icon={SvgRefreshCw}
                    size="md"
                    tooltip={t("toolbar.regenerateButton.tooltip")}
                    aria-label={t("toolbar.regenerateButton.tooltip")}
                    onClick={() => onRegenerate({ messageId, parentMessage })()}
                    data-testid="AgentMessage/regenerate"
                  />
                )}
            </>
          )}
          {trailing}
        </Section>
      </TooltipGroup>
    </>
  );
}
