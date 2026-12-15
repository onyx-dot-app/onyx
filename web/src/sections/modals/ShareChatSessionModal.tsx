"use client";

import { useState } from "react";
import { useTranslations } from "next-intl";
import { ChatSession, ChatSessionSharedStatus } from "@/app/app/types";
import { useChatSessionStore } from "@/app/app/stores/useChatSessionStore";
import { copyText } from "@opal/utils";
import { Modal } from "@opal/components";
import { Button, CopyButton, InputTypeIn, SelectCard } from "@opal/components";
import { ContentAction, toast, Section } from "@opal/layouts";
import { SvgLink, SvgShare, SvgUsers } from "@opal/icons";
import SvgCheck from "@opal/icons/check";
import SvgLock from "@opal/icons/lock";

import type { IconProps } from "@opal/types";
import useChatSessions from "@/hooks/useChatSessions";
import { sharedChatLink } from "@/lib/chat/sharedChat";
import { useSettings } from "@/lib/settings/hooks";

async function generateShareLink(chatSessionId: string) {
  const response = await fetch(`/api/chat/chat-session/${chatSessionId}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ sharing_status: "public" }),
  });

  if (response.ok) {
    return sharedChatLink(chatSessionId);
  }
  return null;
}

async function deleteShareLink(chatSessionId: string) {
  const response = await fetch(`/api/chat/chat-session/${chatSessionId}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ sharing_status: "private" }),
  });

  return response.ok;
}

interface PrivacyOptionProps {
  icon: React.FunctionComponent<IconProps>;
  title: string;
  description: string;
  selected: boolean;
  onClick: () => void;
  ariaLabel?: string;
}

function PrivacyOption({
  icon: Icon,
  title,
  description,
  selected,
  onClick,
  ariaLabel,
}: PrivacyOptionProps) {
  return (
    <SelectCard
      state={selected ? "filled" : "empty"}
      padding={2}
      rounding={2}
      border="none"
      onClick={onClick}
      aria-label={ariaLabel}
    >
      <ContentAction
        font="main-ui-action"
        icon={Icon}
        title={title}
        description={description}
        padding={0}
        color="interactive"
        rightChildren={
          selected ? (
            <SvgCheck
              size={16}
              className="shrink-0 stroke-action-selection-05"
            />
          ) : undefined
        }
      />
    </SelectCard>
  );
}

interface ShareChatSessionModalProps {
  chatSession: ChatSession;
  onClose: () => void;
}

export default function ShareChatSessionModal({
  chatSession,
  onClose,
}: ShareChatSessionModalProps) {
  const t = useTranslations("chat.modals.share");
  const isCurrentlyPublic =
    chatSession.shared_status === ChatSessionSharedStatus.Public;

  const [selectedPrivacy, setSelectedPrivacy] = useState<"private" | "public">(
    isCurrentlyPublic ? "public" : "private"
  );
  // The chat's link while it is shared, else empty. The session prop follows
  // a change only after its list reloads, so this is what the dialog shows.
  const [shareLink, setShareLink] = useState<string>(
    isCurrentlyPublic ? sharedChatLink(chatSession.id) : ""
  );
  const [isLoading, setIsLoading] = useState(false);
  // Another tab can share the chat or make it private while the dialog is
  // open: the reloaded session then says what the chat is.
  const [seenStatus, setSeenStatus] = useState(chatSession.shared_status);
  if (seenStatus !== chatSession.shared_status) {
    setSeenStatus(chatSession.shared_status);
    if (!isLoading) {
      setShareLink(isCurrentlyPublic ? sharedChatLink(chatSession.id) : "");
      setSelectedPrivacy(isCurrentlyPublic ? "public" : "private");
    }
  }
  const { anonymous_user_enabled } = useSettings();
  const updateCurrentChatSessionSharedStatus = useChatSessionStore(
    (state) => state.updateCurrentChatSessionSharedStatus
  );
  const { refreshChatSessions } = useChatSessions();

  const isPublic = shareLink !== "";
  const wantsPublic = selectedPrivacy === "public";
  // One action, named by what the chat is now. It applies the other choice,
  // so it is off while the choice matches the chat.
  const submitButtonText = isPublic
    ? t("makePrivateButton.label")
    : t("createLinkButton.label");
  const submitDisabled = isLoading || wantsPublic === isPublic;

  async function copyShareLink(url: string) {
    const link = document.createElement("a");
    link.href = url;
    link.textContent = url;
    try {
      await copyText(url, link.outerHTML);
    } catch {
      toast.info(t("manualCopyToast.message"));
    }
  }

  async function handleSubmit() {
    setIsLoading(true);
    try {
      if (wantsPublic) {
        const link = await generateShareLink(chatSession.id);
        if (link) {
          setShareLink(link);
          updateCurrentChatSessionSharedStatus(ChatSessionSharedStatus.Public);
          await Promise.all([copyShareLink(link), refreshChatSessions()]);
        } else {
          toast.error(t("generateLinkErrorToast.message"));
        }
      } else {
        const success = await deleteShareLink(chatSession.id);
        if (success) {
          setShareLink("");
          updateCurrentChatSessionSharedStatus(ChatSessionSharedStatus.Private);
          await refreshChatSessions();
          toast.success(t("nowPrivateToast.message"));
          onClose();
        } else {
          toast.error(t("makePrivateErrorToast.message"));
        }
      }
    } catch (e) {
      console.error(e);
      toast.error(t("genericErrorToast.message"));
    } finally {
      setIsLoading(false);
    }
  }

  return (
    <Modal open onOpenChange={(isOpen) => !isOpen && onClose()}>
      <Modal.Content width="sm">
        <Modal.Header
          icon={SvgShare}
          title={t("header.title")}
          // With anonymous access on, a visitor without an account who has
          // the link reads the chat too: the dialog says so.
          description={
            anonymous_user_enabled
              ? t("header.descriptionAnonymous")
              : t("header.description")
          }
          onClose={onClose}
        />
        <Modal.Body twoTone>
          <Section
            justifyContent="start"
            alignItems="stretch"
            height="auto"
            gap={1}
          >
            <PrivacyOption
              icon={SvgLock}
              title={t("privateOption.title")}
              description={t("privateOption.description")}
              selected={selectedPrivacy === "private"}
              onClick={() => setSelectedPrivacy("private")}
              ariaLabel="share-modal-option-private"
            />
            <PrivacyOption
              icon={SvgUsers}
              title={t("organizationOption.title")}
              description={t("organizationOption.description")}
              selected={selectedPrivacy === "public"}
              onClick={() => setSelectedPrivacy("public")}
              ariaLabel="share-modal-option-public"
            />
          </Section>

          {isPublic && wantsPublic && (
            <InputTypeIn
              aria-label="share-modal-link-input"
              variant="readOnly"
              value={shareLink}
              rightChildren={
                <CopyButton
                  getCopyText={() => shareLink}
                  tooltip={t("linkInput.copyTooltip")}
                  size="sm"
                  aria-label="share-modal-copy-link"
                />
              }
            />
          )}
        </Modal.Body>
        <Modal.Footer>
          <Button
            prominence="secondary"
            onClick={onClose}
            aria-label="share-modal-cancel"
          >
            {t("cancelButton.label")}
          </Button>
          <Button
            disabled={submitDisabled}
            onClick={handleSubmit}
            aria-label="share-modal-submit"
            aria-busy={isLoading}
          >
            {submitButtonText}
          </Button>
        </Modal.Footer>
      </Modal.Content>
    </Modal>
  );
}
