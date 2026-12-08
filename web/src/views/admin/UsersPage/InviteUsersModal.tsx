"use client";

import { IconLoader } from "@opal/loaders";
import { useState, useCallback } from "react";
import { useTranslations } from "next-intl";
import {
  BasicModalFooter,
  Button,
  InputTypeInTag,
  Modal,
  type TagItem,
} from "@opal/components";
import {
  SvgAlertTriangle,
  SvgArrowUpRight,
  SvgCheckCircle,
  SvgUsers,
} from "@opal/icons";
import type { IconFunctionComponent } from "@opal/types";
import type { ContentColor } from "@opal/layouts/content/components";
import { Content, toast } from "@opal/layouts";
import { mutate } from "swr";
import { SWR_KEYS } from "@/lib/swr-keys";
import { CONTACT_SALES_URL } from "@/lib/constants";
import { FetchError, fetchErrorDetail } from "@/lib/fetcher";
import { inviteUsers } from "./svc";

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

const EMAIL_REGEX = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;

/** Whitespace and commas both end an address, so either one commits a tag. */
const SEPARATOR_REGEX = /[\s,]+/;

/** The field in the mock is three tag rows tall. */
const EMAIL_FIELD_ROWS = 3;

/** A playground team refusal: an address off the team's domain, or the
 * team's cap on people. Its toast offers to talk to sales. */
function isPlaygroundTeamRefusal(error: unknown): boolean {
  if (!(error instanceof FetchError)) return false;
  return (
    error.info?.error_code === "PLAYGROUND_RESTRICTED" ||
    (error.info?.error_code === "RATE_LIMITED" &&
      error.info?.limit_type === "users")
  );
}

function isValidEmail(value: string): boolean {
  return EMAIL_REGEX.test(value);
}

function normalizeEmail(value: string): string {
  return value.trim().toLowerCase();
}

/** Tags for entries not already present, de-duped case-insensitively. */
function buildTags(entries: string[], existing: TagItem[]): TagItem[] {
  const added: TagItem[] = [];
  for (const entry of entries) {
    const email = normalizeEmail(entry);
    const seen =
      existing.some((tag) => tag.id === email) ||
      added.some((tag) => tag.id === email);
    if (email && !seen) {
      added.push({ id: email, label: email, error: !isValidEmail(email) });
    }
  }
  return added;
}

function buildMessage(
  tags: TagItem[],
  pendingEmail: string,
  validCount: number,
  copy: FieldMessageCopy
): FieldMessage | null {
  if (tags.length === 0 && pendingEmail === "") return null;
  if (tags.some((tag) => tag.error)) {
    return {
      icon: SvgAlertTriangle,
      color: "warning",
      text: copy.someInvalid,
    };
  }
  if (validCount === 0) {
    return {
      icon: SvgAlertTriangle,
      color: "warning",
      text: copy.needsValidEmail,
    };
  }
  return {
    icon: SvgCheckCircle,
    color: "success",
    text: copy.readyCount,
  };
}

// ---------------------------------------------------------------------------
// Types
// ---------------------------------------------------------------------------

interface InviteUsersModalProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
}

interface FieldMessage {
  icon: IconFunctionComponent;
  color: ContentColor;
  text: string;
}

interface FieldMessageCopy {
  someInvalid: string;
  needsValidEmail: string;
  readyCount: string;
}

// ---------------------------------------------------------------------------
// Component
// ---------------------------------------------------------------------------

export default function InviteUsersModal({
  open,
  onOpenChange,
}: InviteUsersModalProps) {
  const t = useTranslations("admin.users");
  const [tags, setTags] = useState<TagItem[]>([]);
  const [inputValue, setInputValue] = useState("");
  const [isSubmitting, setIsSubmitting] = useState(false);

  function addTags(entries: string[]) {
    setTags((prev) => {
      const added = buildTags(entries, prev);
      return added.length > 0 ? [...prev, ...added] : prev;
    });
  }

  function removeTag(id: string) {
    setTags((prev) => prev.filter((tag) => tag.id !== id));
  }

  /** Commits every separator-terminated address, keeping the trailing text. */
  function handleInputChange(next: string) {
    if (!SEPARATOR_REGEX.test(next)) {
      setInputValue(next);
      return;
    }
    const parts = next.split(SEPARATOR_REGEX);
    const trailing = parts.pop() ?? "";
    addTags(parts);
    setInputValue(trailing);
  }

  function handleAdd(value: string) {
    addTags([value]);
    setInputValue("");
  }

  const pendingEmail = normalizeEmail(inputValue);
  const pendingIsValid =
    isValidEmail(pendingEmail) && !tags.some((tag) => tag.id === pendingEmail);
  const validCount =
    tags.filter((tag) => !tag.error).length + (pendingIsValid ? 1 : 0);
  const message = buildMessage(tags, pendingEmail, validCount, {
    someInvalid: t("inviteModal.message.someInvalid"),
    needsValidEmail: t("inviteModal.message.needsValidEmail"),
    readyCount: t("inviteModal.message.readyCount", { count: validCount }),
  });

  const handleClose = useCallback(() => {
    onOpenChange(false);
    // Reset state after close animation
    setTimeout(() => {
      setTags([]);
      setInputValue("");
      setIsSubmitting(false);
    }, 200);
  }, [onOpenChange]);

  /** Route backdrop/ESC closes through handleClose, and block them mid-submit. */
  const handleOpenChange = useCallback(
    (next: boolean) => {
      if (!next) {
        if (!isSubmitting) handleClose();
      } else {
        onOpenChange(next);
      }
    },
    [handleClose, isSubmitting, onOpenChange]
  );

  async function handleInvite() {
    // setTags is not visible until the next render, so submit the locally built list.
    const allTags = [...tags, ...buildTags([inputValue], tags)];
    setTags(allTags);
    setInputValue("");

    const validEmails = allTags
      .filter((tag) => !tag.error)
      .map((tag) => tag.label);

    if (validEmails.length === 0) {
      toast.error(t("inviteModal.toasts.noValidEmails"));
      return;
    }

    setIsSubmitting(true);
    try {
      await inviteUsers(validEmails);
      // Fire-and-forget revalidation so the invitee shows up immediately rather
      // than only on the next SWR focus revalidation. Not awaited: the invite
      // already succeeded, so a failing revalidation GET must not fall into the
      // catch below and surface an error toast / keep the modal open.
      void Promise.all([
        mutate(SWR_KEYS.invitedUsers),
        mutate(SWR_KEYS.acceptedUsers),
        mutate(SWR_KEYS.userCounts),
      ]).catch(() => {});
      toast.success(
        t("inviteModal.toasts.invited", { count: validEmails.length })
      );
      handleClose();
    } catch (err) {
      const message =
        fetchErrorDetail(err) ??
        (err instanceof Error
          ? err.message
          : t("inviteModal.toasts.inviteFailed"));
      toast.error(message, {
        action: isPlaygroundTeamRefusal(err)
          ? {
              icon: SvgArrowUpRight,
              label: t("inviteModal.toasts.talkToSales"),
              onClick: () =>
                window.open(CONTACT_SALES_URL, "_blank", "noopener,noreferrer"),
            }
          : undefined,
      });
    } finally {
      setIsSubmitting(false);
    }
  }

  return (
    <Modal open={open} onOpenChange={handleOpenChange}>
      <Modal.Content width="sm" height="fit">
        <Modal.Header
          icon={SvgUsers}
          title={t("inviteModal.title")}
          onClose={isSubmitting ? undefined : handleClose}
        />

        <Modal.Body alignItems="stretch" gap={1}>
          <InputTypeInTag
            tags={tags}
            onRemoveTag={removeTag}
            onAdd={handleAdd}
            value={inputValue}
            onChange={handleInputChange}
            placeholder={t("inviteModal.emails.placeholder")}
            minRows={EMAIL_FIELD_ROWS}
            focusOnMount
          />
          {message && (
            <Content
              font="secondary-body"
              icon={message.icon}
              title={message.text}
              color={message.color}
              titleColor="text-03"
              role="status"
            />
          )}
        </Modal.Body>

        <Modal.Footer>
          <BasicModalFooter
            cancel={
              <Button
                disabled={isSubmitting}
                prominence="tertiary"
                onClick={handleClose}
              >
                {t("inviteModal.cancelButton.label")}
              </Button>
            }
            submit={
              <Button
                disabled={isSubmitting || validCount === 0}
                icon={isSubmitting ? IconLoader : undefined}
                onClick={handleInvite}
              >
                {t("inviteModal.submitButton.label")}
              </Button>
            }
          />
        </Modal.Footer>
      </Modal.Content>
    </Modal>
  );
}
