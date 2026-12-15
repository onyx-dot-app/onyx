"use client";

import { useState, useCallback, useMemo } from "react";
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
import {
  SvgPlayCircle,
  SvgRefreshCw,
  SvgThumbsDown,
  SvgThumbsUp,
} from "@opal/icons";
import { Disabled } from "@opal/core";
import { markdown } from "@opal/utils";
import { ADMIN_ROUTES } from "@/lib/admin-routes";
import { useUser } from "@/providers/UserProvider";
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
  const { isAdmin } = useUser();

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

          {!navigationOnly && (
            <>
              <CopyButton
                getCopyContent={getCopyContent}
                size="sm"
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
                    size="sm"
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
                    size="sm"
                    data-testid="AgentMessage/dislike-button"
                  />
                </>
              )}
              {ttsEnabled ? (
                <TTSButton getText={getSpokenText} />
              ) : (
                // No text-to-speech model is set: the button stays, off, and
                // says what to set up, as the Default Models page does for a
                // section with no model. The tooltip can hold a link, so it
                // is `Disabled`'s.
                <Disabled
                  disabled
                  tooltip={
                    isAdmin
                      ? markdown(
                          t("tts.setup.adminTooltip", {
                            url: ADMIN_ROUTES.LLM_MODELS.path,
                          })
                        )
                      : t("tts.setup.tooltip")
                  }
                  tooltipSide="top"
                >
                  <Button
                    icon={SvgPlayCircle}
                    prominence="tertiary"
                    size="sm"
                    aria-label={t("tts.playButton.tooltip")}
                    data-testid="AgentMessage/tts-button"
                  />
                </Disabled>
              )}

              {/* A read-only model label where regenerate is unavailable. */}
              {readOnlyModelName && (
                <SelectButton
                  chevron
                  disabled
                  size="sm"
                  labelFont="main-ui-body"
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
                    size="sm"
                    tooltip={t("toolbar.regenerateButton.tooltip")}
                    aria-label={t("toolbar.regenerateButton.tooltip")}
                    onClick={() => onRegenerate({ messageId, parentMessage })()}
                    data-testid="AgentMessage/regenerate"
                  />
                )}
            </>
          )}
        </Section>
      </TooltipGroup>
    </>
  );
}
