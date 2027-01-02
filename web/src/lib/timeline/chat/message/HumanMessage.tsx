"use client";

import React, { useEffect, useMemo, useState } from "react";
import { FileDescriptor } from "@/app/app/types";
import type { MinimalOnyxDocument } from "@/lib/search/types";
import "katex/dist/katex.min.css";
import MessageSwitcher from "@/lib/timeline/chat/message/MessageSwitcher";
import { cn, richNodes } from "@opal/utils";
import {
  Badge,
  Button,
  CopyButton,
  Fold,
  Text,
  Hoverable,
} from "@opal/components";
import {
  SvgChevronDown,
  SvgChevronUp,
  SvgEdit,
  SvgAgent,
  SvgLink,
  SvgSparkle,
} from "@opal/icons";
import { Section } from "@opal/layouts";
import { MESSAGE_TOOLBAR_LEAD } from "@/lib/chat/layout";
import MessageNavigation from "./MessageNavigation";
import FileDisplay from "./FileDisplay";
import MessageFooter from "@/lib/timeline/chat/message/MessageFooter";
import { CodeBlockBody } from "@/lib/timeline/components/bodies/CodeBlockBody";
import {
  quoteRanges,
  userMessageParts,
  type StyledText,
} from "@/lib/chat/userMessageParts";
import { SentTaskBoxes } from "@/lib/chat/components";
import { useIsSharedChat } from "@/lib/chat/hooks";
import type { ComposedMention, MessageEdit, Mention } from "@/lib/chat/types";
import type { IconFunctionComponent, IconProps } from "@opal/types";
import { useTranslations } from "next-intl";
import { chatFindTextKey } from "@/lib/chatFind/match";
import { selectedTileText } from "@/lib/contentEditable";
import { CHAT_FIND_UNFOLD_EVENT } from "@/lib/chatFind/highlights";
import { useAgents } from "@/lib/agents/hooks";
import AgentAvatar from "@/refresh-components/avatars/AgentAvatar";
import { withLoadableImage } from "@/sections/chat/AnswerAgentLabel";

const MENTION_CHIP_ICONS: Record<Mention["type"], IconFunctionComponent> = {
  skill: SvgSparkle,
  integration: SvgLink,
  agent: SvgAgent,
};

/** An agent's chip, with the agent's own avatar. A viewer who cannot load
 * the agent sees its initial. */
function AgentMentionBadge({
  personaId,
  name,
}: {
  personaId: number;
  name: string;
}) {
  const { agents } = useAgents();
  const icon = useMemo(() => {
    const agent = withLoadableImage(
      agents.find((each) => each.id === personaId) ?? { id: personaId, name },
      agents
    );
    return function AgentChipIcon({ size }: IconProps) {
      return <AgentAvatar agent={agent} size={size ?? 16} />;
    };
  }, [agents, personaId, name]);
  return <Badge icon={icon} title={name} color="info" size={5} />;
}

interface HumanMessageBubbleProps {
  content: string;
  // What the question mentioned; each `/name` shows as a chip.
  mentions?: ComposedMention[];
  /** Marks the text for find in chat (`chatFindTextKey`). */
  findKey?: string;
}

/** The height of a folded question, as a spacing step: 18rem. */
const FOLD_PEEK = 72;

/** A run of the question with its marks, styled as in the composer
 * (`app/css/content-editable.css`). */
function StyledRun({ run }: { run: StyledText }) {
  if (run.href)
    return (
      <a
        href={run.href}
        target="_blank"
        rel="noopener noreferrer"
        data-md={run.marks}
      >
        {run.text}
      </a>
    );
  if (!run.marks) return run.text;
  return <span data-md={run.marks}>{run.text}</span>;
}

export function HumanMessageBubble({
  content,
  mentions,
  findKey,
}: HumanMessageBubbleProps) {
  const t = useTranslations("chat.messages.humanMessage");
  const [foldElement, setFoldElement] = useState<HTMLDivElement | null>(null);
  const [textElement, setTextElement] = useState<HTMLDivElement | null>(null);
  const [expanded, setExpanded] = useState(false);
  // Whether the text is taller than a folded bubble. It reads the text and
  // not the fold's box, so it holds while the fold opens and closes.
  const [foldable, setFoldable] = useState(false);
  useEffect(() => {
    if (!textElement) return;
    const measure = () => {
      const rem = parseFloat(
        getComputedStyle(document.documentElement).fontSize
      );
      setFoldable(textElement.offsetHeight > (FOLD_PEEK / 4) * rem + 1);
    };
    const observer = new ResizeObserver(measure);
    observer.observe(textElement);
    measure();
    return () => observer.disconnect();
  }, [textElement]);
  const clipped = foldable && !expanded;
  // Find scrolls to its match when the fold stops being "closed". That must
  // wait for the full height: a scroll during the opening animation stops
  // at the end of a page that is still short. So each way to unfold sets
  // `opening`, and the fold's height clears it.
  const [opening, setOpening] = useState(false);
  useEffect(() => {
    if (!foldElement) return;
    const unfold = () => {
      setExpanded(true);
      setOpening(true);
    };
    // Tab can focus a link below the fold's edge, where it cannot scroll
    // into view.
    const showFocused = (event: FocusEvent) => {
      if (
        event.target instanceof Element &&
        event.target.getBoundingClientRect().bottom >
          foldElement.getBoundingClientRect().bottom
      ) {
        setExpanded(true);
        setOpening(true);
      }
    };
    foldElement.addEventListener(CHAT_FIND_UNFOLD_EVENT, unfold);
    foldElement.addEventListener("focusin", showFocused);
    return () => {
      foldElement.removeEventListener(CHAT_FIND_UNFOLD_EVENT, unfold);
      foldElement.removeEventListener("focusin", showFocused);
    };
  }, [foldElement]);
  useEffect(() => {
    if (!opening || !foldElement || !textElement) return;
    const check = () => {
      if (foldElement.offsetHeight >= textElement.offsetHeight - 1)
        setOpening(false);
    };
    const observer = new ResizeObserver(check);
    observer.observe(foldElement);
    check();
    return () => observer.disconnect();
  }, [opening, foldElement, textElement]);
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
    const runs = part.inline.map((run, runIndex) =>
      "marks" in run ? (
        <StyledRun key={`text-${runIndex}`} run={run} />
      ) : (
        <span
          key={`mention-${run.index}`}
          data-testid="mention-chip"
          data-mention-type={run.type}
          data-rich-tile=""
          data-text={run.token}
          // A chip shows its whole name; it is cut only at the line's width.
          className="sent-mention-chip inline-block align-middle"
        >
          {run.type === "agent" ? (
            <AgentMentionBadge personaId={run.persona_id} name={run.name} />
          ) : (
            <Badge
              icon={MENTION_CHIP_ICONS[run.type]}
              title={run.name}
              color="info"
              size={5}
            />
          )}
        </span>
      )
    );
    // A quote is one inline box, so each of its lines gets the quote bar.
    const inline: React.ReactNode[] = [];
    let shown = 0;
    for (const [start, end] of quoteRanges(part.inline)) {
      inline.push(
        ...runs.slice(shown, start),
        <span key={`quote-${start}`} data-md-quote="">
          {runs.slice(start, end)}
        </span>
      );
      shown = end;
    }
    inline.push(...runs.slice(shown));
    return (
      // The 2px inset is on the block, not the text's span, so every wrapped
      // line keeps it and a line's trailing space cannot push past the edge.
      <div
        key={index}
        className="whitespace-break-spaces px-[2px] [&>span]:px-0"
      >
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
      // The marks show without their delimiters (`content-editable.css`).
      data-md-view=""
      // A fixed cap, not a share of the column, so a narrow screen keeps
      // more width; the start margin keeps it clear of the other side. The
      // square end-end corner is the bubble's point. Inline code has the
      // bubble's own fill, so it takes a lighter one here.
      className="ms-12 me-1 min-w-10 max-w-150 break-anywhere rounded-ss-16 rounded-se-16 rounded-es-16 bg-background-tint-02 px-3 py-2 [&_[data-md~=code]]:bg-background-tint-00"
      onCopy={(e) => {
        const selection = window.getSelection();
        if (selection) {
          e.preventDefault();
          const raw = selectedTileText(e.currentTarget) ?? selection.toString();
          const text = parts.some((part) => part.kind === "code")
            ? raw
            : raw.replace(/\n{2,}/g, "\n").trim();
          e.clipboardData.setData("text/plain", text);
        }
      }}
    >
      <div
        ref={setFoldElement}
        data-chat-find-fold={clipped || opening ? "closed" : undefined}
        className={cn(
          clipped &&
            "[mask-image:linear-gradient(to_bottom,black_calc(100%-3rem),transparent)]"
        )}
      >
        <Fold open={expanded} peek={FOLD_PEEK}>
          <div ref={setTextElement} className="relative">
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
            <SentTaskBoxes root={textElement} text={content} />
          </div>
        </Fold>
      </div>
      {foldable && (
        // The button's own padding would set its label in from the text.
        <div className="-ms-2 mt-1">
          <Button
            prominence="tertiary"
            size="sm"
            rightIcon={expanded ? SvgChevronUp : SvgChevronDown}
            aria-expanded={expanded}
            onClick={() => {
              // Find can select a match while the fold opens, whatever
              // opened it.
              setOpening(!expanded);
              setExpanded(!expanded);
            }}
          >
            {expanded
              ? t("foldButton.collapseLabel")
              : t("foldButton.expandLabel")}
          </Button>
        </div>
      )}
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
  // Only the owner edits a question or switches its versions.
  const shared = useIsSharedChat();

  const siblingIndex = otherMessagesCanSwitchTo?.indexOf(nodeId) ?? -1;
  const selectSibling = (index: number) => {
    const sibling = otherMessagesCanSwitchTo?.[index];
    if (sibling === undefined) return;
    stopGenerating?.();
    onMessageSelection?.(sibling);
  };

  const hasText = Boolean(content.trim()) || !files?.length;
  const canSwitch =
    siblingIndex >= 0 &&
    !shared &&
    !!onMessageSelection &&
    !!otherMessagesCanSwitchTo &&
    otherMessagesCanSwitchTo.length > 1;
  const canEdit = !!onEdit && !shared && messageId != null;
  // No jump to the actions when the message has none that take focus. The
  // version switch is disabled while the reply streams.
  const hasActions =
    hasText || (canSwitch && !disableSwitchingForStreaming) || canEdit;

  return (
    <Hoverable.Root group="message">
      <Section
        id="onyx-human-message"
        justifyContent="start"
        alignItems="end"
        height="fit"
        gap={MESSAGE_TOOLBAR_LEAD}
        className="relative"
      >
        {/* The body. */}
        <Section justifyContent="start" alignItems="end" height="fit" gap={0}>
          <MessageNavigation
            speaker="user"
            actionsId={hasActions ? actionsId : undefined}
          />
          <FileDisplay
            files={files || []}
            setPresentingDocument={setPresentingDocument}
          />
          {/* Files sent with no text have no bubble. */}
          {hasText && (
            <HumanMessageBubble
              content={content}
              mentions={mentions}
              findKey={chatFindTextKey("user", nodeId)}
            />
          )}
        </Section>
        <MessageFooter
          align="end"
          timeSent={timeSent}
          id={actionsId}
          // The band's inset puts the last icon on the chat flow rail, where a
          // step's fold chevron ends.
        >
          {canSwitch && (
            <MessageSwitcher
              disableForStreaming={disableSwitchingForStreaming}
              currentPage={siblingIndex + 1}
              totalPages={otherMessagesCanSwitchTo.length}
              handlePrevious={() => selectSibling(siblingIndex - 1)}
              handleNext={() => selectSibling(siblingIndex + 1)}
            />
          )}
          {hasText && (
            <CopyButton
              getCopyText={() => content}
              prominence="tertiary"
              size="md"
              data-testid="HumanMessage/copy-button"
            />
          )}
          {canEdit && (
            <Button
              icon={SvgEdit}
              prominence="tertiary"
              size="md"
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
        </MessageFooter>
      </Section>
    </Hoverable.Root>
  );
});

export default HumanMessage;
