"use client";

import React, { useEffect, useMemo, useState } from "react";
import { FileDescriptor } from "@/app/app/types";
import type { MinimalOnyxDocument } from "@/lib/search/types";
import "katex/dist/katex.min.css";
import MessageSwitcher from "@/lib/timeline/chat/message/MessageSwitcher";
import { cn, richNodes } from "@opal/utils";
import { Badge, Button, CopyButton, Text } from "@opal/components";
import {
  SvgChevronDown,
  SvgChevronUp,
  SvgEdit,
  SvgLink,
  SvgSparkle,
} from "@opal/icons";
import { Section } from "@opal/layouts";
import { useOverflow } from "@opal/hooks";
import MessageNavigation from "./MessageNavigation";
import FileDisplay from "./FileDisplay";
import MessageTime from "@/lib/timeline/chat/message/MessageTime";
import {
  MESSAGE_ACTION_SIZING,
  MESSAGE_FOOTER_REVEAL,
} from "@/lib/chat/layout";
import { CodeBlockBody } from "@/lib/timeline/components/bodies/CodeBlockBody";
import { userMessageParts } from "@/lib/chat/userMessageParts";
import type { ComposedMention, MessageEdit, Mention } from "@/lib/chat/types";
import type { IconFunctionComponent } from "@opal/types";
import { useTranslations } from "next-intl";
import { chatFindTextKey } from "@/lib/chatFind/match";
import { selectedTileText } from "@/lib/contentEditable";
import { CHAT_FIND_UNFOLD_EVENT } from "@/lib/chatFind/highlights";

const MENTION_CHIP_ICONS: Record<Mention["type"], IconFunctionComponent> = {
  skill: SvgSparkle,
  integration: SvgLink,
};

interface HumanMessageBubbleProps {
  content: string;
  // What the question mentioned; each `/name` shows as a chip.
  mentions?: ComposedMention[];
  /** Marks the text for find in chat (`chatFindTextKey`). */
  findKey?: string;
}

export function HumanMessageBubble({
  content,
  mentions,
  findKey,
}: HumanMessageBubbleProps) {
  const t = useTranslations("chat.messages.humanMessage");
  const [textElement, setTextElement] = useState<HTMLDivElement | null>(null);
  const [expanded, setExpanded] = useState(false);
  const clipped = useOverflow(textElement);
  useEffect(() => {
    if (!textElement) return;
    const unfold = () => setExpanded(true);
    textElement.addEventListener(CHAT_FIND_UNFOLD_EVENT, unfold);
    return () =>
      textElement.removeEventListener(CHAT_FIND_UNFOLD_EVENT, unfold);
  }, [textElement]);
  const parts = useMemo(
    () => userMessageParts(content, mentions),
    [content, mentions]
  );
  const body = parts.map((part, index) => {
    if (part.kind === "code")
      return (
        <CodeBlockBody
          key={index}
          code={part.text}
          language={part.language}
          fileName={part.fileName}
        />
      );
    const inline = part.inline.map((run) =>
      typeof run === "string" ? (
        run
      ) : (
        <span
          key={run.index}
          data-testid="mention-chip"
          data-mention-type={run.type}
          data-rich-tile=""
          data-text={run.token}
          className="inline-block align-middle"
        >
          <Badge
            icon={MENTION_CHIP_ICONS[run.type]}
            title={run.name}
            color="info"
            size={5}
          />
        </span>
      )
    );
    return (
      <div key={index} className="whitespace-break-spaces">
        <Text
          dir="auto"
          font="main-content-body"
          color="text-04"
          wordWrap="wrap-anywhere"
        >
          {richNodes(inline)}
        </Text>
      </div>
    );
  });

  return (
    <div
      data-testid="human-message-bubble"
      className="min-w-0 max-w-[min(84%,37.5rem)]"
    >
      <div
        className="min-w-0 break-anywhere rounded-16 bg-background-tint-02 px-4 py-2.5"
        onCopy={(e) => {
          const selection = window.getSelection();
          if (selection) {
            e.preventDefault();
            const raw =
              selectedTileText(e.currentTarget) ?? selection.toString();
            const text = parts.some((part) => part.kind === "code")
              ? raw
              : raw.replace(/\n{2,}/g, "\n").trim();
            e.clipboardData.setData("text/plain", text);
          }
        }}
      >
        <div
          ref={setTextElement}
          data-chat-find-fold={clipped && !expanded ? "closed" : undefined}
          className={cn(
            !expanded && "max-h-72 overflow-hidden",
            clipped &&
              "[mask-image:linear-gradient(to_bottom,black_70%,transparent)]"
          )}
        >
          <Section
            alignItems="stretch"
            justifyContent="start"
            height="fit"
            gap={2}
            className="min-w-0"
            data-chat-find-text={findKey}
          >
            {body}
          </Section>
        </div>
        {(clipped || expanded) && (
          <Button
            prominence="tertiary"
            size="sm"
            rightIcon={expanded ? SvgChevronUp : SvgChevronDown}
            aria-expanded={expanded}
            onClick={() => setExpanded((value) => !value)}
          >
            {expanded
              ? t("foldButton.collapseLabel")
              : t("foldButton.expandLabel")}
          </Button>
        )}
      </div>
    </div>
  );
}

interface HumanMessageProps {
  content: string;
  files?: FileDescriptor[];
  setPresentingDocument: (document: MinimalOnyxDocument) => void;
  mentions?: ComposedMention[];
  timeSent?: string;

  nodeId: number;
  messageId?: number | null;
  otherMessagesCanSwitchTo?: number[];
  onMessageSelection?: (nodeId: number) => void;

  /** Starts an edit of this message in the composer. */
  onEdit?: (edit: MessageEdit) => void;

  stopGenerating?: () => void;
  disableSwitchingForStreaming?: boolean;
}

const HumanMessage = React.memo(function HumanMessage({
  content,
  files,
  setPresentingDocument,
  mentions,
  timeSent,
  nodeId,
  messageId,
  otherMessagesCanSwitchTo,
  onEdit,
  onMessageSelection,
  stopGenerating,
  disableSwitchingForStreaming = false,
}: HumanMessageProps) {
  const t = useTranslations("chat.messages");
  const actionsId = React.useId();

  const siblingIndex = otherMessagesCanSwitchTo?.indexOf(nodeId) ?? -1;
  const selectSibling = (index: number) => {
    const sibling = otherMessagesCanSwitchTo?.[index];
    if (sibling === undefined) return;
    stopGenerating?.();
    onMessageSelection?.(sibling);
  };

  return (
    <Section
      id="onyx-human-message"
      justifyContent="end"
      alignItems="stretch"
      height="fit"
      gap={0}
      className="group/message relative"
    >
      <MessageNavigation speaker="user" actionsId={actionsId} />
      <FileDisplay
        files={files || []}
        setPresentingDocument={setPresentingDocument}
      />
      <Section flexDirection="row" justifyContent="end" height="fit" gap={0}>
        <HumanMessageBubble
          content={content}
          mentions={mentions}
          findKey={chatFindTextKey("user", nodeId)}
        />
      </Section>
      <Section
        flexDirection="row"
        justifyContent="end"
        alignItems="center"
        height="fit"
        gap={0.5}
        padding={[1, 0, 0, 0]}
        id={actionsId}
        className={cn(MESSAGE_FOOTER_REVEAL, MESSAGE_ACTION_SIZING)}
      >
        {siblingIndex >= 0 &&
          onMessageSelection &&
          otherMessagesCanSwitchTo &&
          otherMessagesCanSwitchTo.length > 1 && (
            <MessageSwitcher
              disableForStreaming={disableSwitchingForStreaming}
              currentPage={siblingIndex + 1}
              totalPages={otherMessagesCanSwitchTo.length}
              handlePrevious={() => selectSibling(siblingIndex - 1)}
              handleNext={() => selectSibling(siblingIndex + 1)}
            />
          )}
        <CopyButton
          getCopyText={() => content}
          prominence="tertiary"
          size="sm"
          data-testid="HumanMessage/copy-button"
        />
        {onEdit && messageId != null && (
          <Button
            icon={SvgEdit}
            prominence="tertiary"
            size="sm"
            aria-label={t("humanMessage.editButton.tooltip")}
            tooltip={t("humanMessage.editButton.tooltip")}
            onClick={() =>
              onEdit({
                messageId,
                message: content,
                mentions: mentions ?? [],
                files: files ?? [],
              })
            }
            data-testid="HumanMessage/edit-button"
          />
        )}
        {timeSent && (
          <div className="px-1">
            <MessageTime timeSent={timeSent} size="xs" />
          </div>
        )}
      </Section>
    </Section>
  );
});

export default HumanMessage;
