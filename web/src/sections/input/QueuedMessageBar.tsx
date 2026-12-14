"use client";

import { useTranslations } from "next-intl";
import KeyHints from "@/sections/input/KeyHints";
import { useEffect, useRef, useState } from "react";
import { Text, Button, Presence } from "@opal/components";
import { SvgTrash, SvgEdit, SvgArrowUp } from "@opal/icons";
import { cn } from "@opal/utils";
import { QueuedMessage } from "@/app/app/types";
import type { PendingChatMessage } from "@/lib/chat/types";

type QueueItem = QueuedMessage | PendingChatMessage;

/** A row on screen: a queued message, or one that left and plays its exit. */
interface QueueRow {
  item: QueueItem;
  leaving: boolean;
}

/** The new messages in their order, with each message that left kept at its
 *  old position until its exit ends. */
function mergeRows(rows: QueueRow[], messages: readonly QueueItem[]) {
  const ids = new Set(messages.map((item) => item.id));
  const next: QueueRow[] = messages.map((item) => ({ item, leaving: false }));
  rows.forEach((row, index) => {
    if (ids.has(row.item.id)) return;
    next.splice(Math.min(index, next.length), 0, { ...row, leaving: true });
  });
  return next;
}

interface QueuedMessageBarProps {
  /** A local queue or the chat's server-owned pending messages. */
  messages: readonly (QueuedMessage | PendingChatMessage)[];
  highlightedId: (QueuedMessage | PendingChatMessage)["id"] | null;
  onDiscard: (index: number) => void;
  onEdit?: (index: number) => void;
  onSendNow?: (index: number) => void;
  disabled?: boolean;
  canEdit?: boolean;
}

function QueuedMessageBar({
  messages,
  highlightedId,
  onDiscard,
  onEdit,
  onSendNow,
  disabled = false,
  canEdit = true,
}: QueuedMessageBarProps) {
  const t = useTranslations("chat.input");
  const highlightedItemRef = useRef<HTMLDivElement>(null);
  const [rows, setRows] = useState<QueueRow[]>(() =>
    messages.map((item) => ({ item, leaving: false }))
  );
  const [shownMessages, setShownMessages] = useState(messages);
  if (shownMessages !== messages) {
    setShownMessages(messages);
    setRows(mergeRows(rows, messages));
  }

  useEffect(() => {
    highlightedItemRef.current?.scrollIntoView({
      block: "nearest",
      inline: "nearest",
    });
  }, [highlightedId]);

  // Each row opens and closes with Presence, so the bar does too.
  return (
    <div className="max-h-[min(16rem,30dvh)] overflow-y-auto overscroll-contain">
      <div role="list">
        {rows.map(({ item, leaving }) => {
          const index = messages.indexOf(item);
          const isHighlighted = !leaving && highlightedId === item.id;
          const text = "text" in item ? item.text : item.message;

          return (
            <Presence
              key={item.id}
              show={!leaving}
              grow
              onExited={() =>
                setRows((current) =>
                  current.filter(
                    (row) => !(row.leaving && row.item.id === item.id)
                  )
                )
              }
            >
              <div className="pb-1.5">
                <div
                  ref={isHighlighted ? highlightedItemRef : undefined}
                  data-testid="queued-message-bar"
                  className={cn(
                    "bg-background-neutral-02 rounded-12 border px-3 py-1.5 flex items-center gap-2",
                    isHighlighted ? "border-border-03" : "border-border-01"
                  )}
                  role="listitem"
                  aria-current={isHighlighted || undefined}
                >
                  <div
                    className="flex-1 min-w-0 overflow-hidden whitespace-nowrap"
                    style={{
                      maskImage:
                        "linear-gradient(to right, black 80%, transparent 100%)",
                      WebkitMaskImage:
                        "linear-gradient(to right, black 80%, transparent 100%)",
                    }}
                  >
                    <Text font="secondary-body" color="text-03">
                      {text}
                    </Text>
                  </div>
                  {isHighlighted && (
                    <KeyHints
                      hints={[
                        {
                          glyph: "↵",
                          label: t(
                            onSendNow
                              ? "queuedMessageBar.sendHint.label"
                              : "queuedMessageBar.editHint.label"
                          ),
                        },
                        {
                          glyph: "⌫",
                          label: t("queuedMessageBar.removeHint.label"),
                        },
                      ]}
                    />
                  )}
                  {onSendNow && (
                    <Button
                      icon={SvgArrowUp}
                      prominence="tertiary"
                      size="xs"
                      disabled={disabled || leaving}
                      aria-label={t("queuedMessageBar.sendButton.ariaLabel", {
                        message: text,
                      })}
                      tooltip={t("queuedMessageBar.sendButton.tooltip")}
                      onClick={() => onSendNow(index)}
                    />
                  )}
                  {onEdit && (
                    <Button
                      icon={SvgEdit}
                      aria-label={t("queuedMessageBar.editButton.ariaLabel", {
                        message: text,
                      })}
                      prominence="tertiary"
                      size="xs"
                      disabled={disabled || leaving || !canEdit}
                      tooltip={t(
                        canEdit
                          ? "queuedMessageBar.editButton.tooltip"
                          : "queuedMessageBar.editButton.clearDraftTooltip"
                      )}
                      onClick={() => onEdit(index)}
                    />
                  )}
                  <Button
                    disabled={disabled || leaving}
                    icon={SvgTrash}
                    aria-label={t("queuedMessageBar.discardButton.ariaLabel", {
                      message: text,
                    })}
                    prominence="tertiary"
                    size="xs"
                    tooltip={t("queuedMessageBar.discardButton.tooltip")}
                    onClick={() => onDiscard(index)}
                  />
                </div>
              </div>
            </Presence>
          );
        })}
      </div>
    </div>
  );
}

export default QueuedMessageBar;
