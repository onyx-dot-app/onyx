"use client";

import { Fragment, useState, useRef, useEffect, useCallback } from "react";
import { useTranslations } from "next-intl";
import { Text, Modal } from "@opal/components";
import { InputTextArea, InputTypeIn } from "@opal/components";
import { Button, Divider } from "@opal/components";
import CharacterCount from "@/refresh-components/CharacterCount";
import TextSeparator from "@/refresh-components/TextSeparator";
import { toast, Section } from "@opal/layouts";
import { useModalClose } from "@opal/components";
import { SvgAddLines, SvgMinusCircle, SvgPlusCircle } from "@opal/icons";
import {
  useMemoryManager,
  MAX_MEMORY_LENGTH,
  MAX_MEMORY_COUNT,
  LocalMemory,
} from "@/hooks/useMemoryManager";
import { cn, prefersReducedMotion } from "@opal/utils";
import { useUser } from "@/providers/UserProvider";
import useUserPersonalization from "@/hooks/useUserPersonalization";
import type { MemoryItem } from "@/lib/types";
import { useSettings } from "@/lib/settings/hooks";

interface MemoryItemProps {
  memory: LocalMemory;
  originalIndex: number;
  onUpdate: (index: number, value: string) => void;
  onBlur: (index: number) => void;
  onRemove: (index: number) => void;
  shouldFocus?: boolean;
  onFocused?: () => void;
  shouldHighlight?: boolean;
  onHighlighted?: () => void;
}

function MemoryItem({
  memory,
  originalIndex,
  onUpdate,
  onBlur,
  onRemove,
  shouldFocus,
  onFocused,
  shouldHighlight,
  onHighlighted,
}: MemoryItemProps) {
  const t = useTranslations("settings.memory");
  const [isFocused, setIsFocused] = useState(false);
  const [isHighlighting, setIsHighlighting] = useState(false);
  const textareaRef = useRef<HTMLTextAreaElement>(null);
  const wrapperRef = useRef<HTMLDivElement>(null);

  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- moves DOM focus to the end of the textarea when asked
  useEffect(() => {
    if (shouldFocus && textareaRef.current) {
      const el = textareaRef.current;
      el.focus();
      el.selectionStart = el.selectionEnd = el.value.length;
      onFocused?.();
    }
  }, [shouldFocus, onFocused]);

  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- scrolls the card into view and runs the highlight timer
  useEffect(() => {
    if (!shouldHighlight) return;

    wrapperRef.current?.scrollIntoView({
      block: "start",
      behavior: prefersReducedMotion() ? "auto" : "smooth",
    });
    setIsHighlighting(true);

    const timer = setTimeout(() => {
      setIsHighlighting(false);
      onHighlighted?.();
    }, 1000);

    return () => clearTimeout(timer);
  }, [shouldHighlight, onHighlighted]);

  return (
    <div
      ref={wrapperRef}
      className={cn(
        "rounded-08 w-full p-0.5 border border-transparent",
        "transition-colors ",
        isHighlighting &&
          "bg-action-selection-01 hover:bg-action-selection-01 border-action-selection-05 duration-700"
      )}
    >
      <Section gap={1} alignItems="start">
        <Section flexDirection="row" alignItems="start" gap={2}>
          <InputTextArea
            ref={textareaRef}
            placeholder={t("item.placeholder")}
            value={memory.content}
            onChange={(e) => onUpdate(originalIndex, e.target.value)}
            onFocus={() => setIsFocused(true)}
            onBlur={() => {
              setIsFocused(false);
              void onBlur(originalIndex);
            }}
            onKeyDown={(e) => {
              if (
                e.key === "Enter" &&
                !e.shiftKey &&
                !e.nativeEvent.isComposing
              ) {
                e.preventDefault();
                textareaRef.current?.blur();
              }
            }}
            rows={1}
            autoResize
            maxRows={3}
            maxLength={MAX_MEMORY_LENGTH}
            resizable={false}
          />
          <Button
            disabled={!memory.content.trim() && memory.isNew}
            prominence="tertiary"
            icon={SvgMinusCircle}
            onClick={() => void onRemove(originalIndex)}
            aria-label={t("removeLineButton.label")}
            tooltip={t("removeLineButton.label")}
          />
        </Section>
        <div
          className={isFocused ? "visible" : "invisible h-0 overflow-hidden"}
        >
          <CharacterCount value={memory.content} limit={MAX_MEMORY_LENGTH} />
        </div>
      </Section>
    </div>
  );
}

function resolveTargetMemoryId(
  targetMemoryId: number | null | undefined,
  targetIndex: number | null | undefined,
  memories: MemoryItem[]
): number | null {
  if (targetMemoryId != null) return targetMemoryId;

  if (targetIndex != null && memories.length > 0) {
    // Backend index is ASC (oldest-first), frontend displays DESC (newest-first)
    const descIdx = memories.length - 1 - targetIndex;
    return memories[descIdx]?.id ?? null;
  }

  return null;
}

interface MemoriesModalProps {
  memories?: MemoryItem[];
  onSaveMemories?: (memories: MemoryItem[]) => Promise<boolean>;
  onClose?: () => void;
  initialTargetMemoryId?: number | null;
  initialTargetIndex?: number | null;
  highlightOnOpen?: boolean;
  focusNewLine?: boolean;
}

export default function MemoriesModal({
  memories: memoriesProp,
  onSaveMemories: onSaveMemoriesProp,
  onClose,
  initialTargetMemoryId,
  initialTargetIndex,
  highlightOnOpen = false,
  focusNewLine = false,
}: MemoriesModalProps) {
  const t = useTranslations("settings.memory");
  const { appName } = useSettings();
  const close = useModalClose(onClose);
  // Always start with an empty card; optionally focus it (View/Add button)
  const [initialEmptyMemoryId] = useState(() => Date.now());
  const [focusMemoryId, setFocusMemoryId] = useState<number | null>(
    focusNewLine ? initialEmptyMemoryId : null
  );

  // Self-fetching: when no props provided, fetch from UserProvider
  const { user, refreshUser, updateUserPersonalization } = useUser();
  const { handleSavePersonalization } = useUserPersonalization(
    user,
    updateUserPersonalization,
    {
      onSuccess: () => toast.success(t("toasts.saved")),
      onError: () => toast.error(t("toasts.saveFailed")),
    }
  );

  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- refreshes the user from the server on mount when no memories prop is given
  useEffect(() => {
    if (memoriesProp === undefined) {
      void refreshUser();
    }
    // Only run on mount
  }, []);

  const internalSaveMemories = useCallback(
    async (newMemories: MemoryItem[]): Promise<boolean> => {
      const result = await handleSavePersonalization(
        { memories: newMemories },
        true
      );
      return !!result;
    },
    [handleSavePersonalization]
  );

  const effectiveMemories =
    memoriesProp ?? user?.personalization?.memories ?? [];
  const effectiveSave = onSaveMemoriesProp ?? internalSaveMemories;

  // Drives scroll-into-view + highlight when opening from a FileTile click
  const [highlightMemoryId, setHighlightMemoryId] = useState<number | null>(
    null
  );

  const [syncedTarget, setSyncedTarget] = useState<{
    id: typeof initialTargetMemoryId;
    index: typeof initialTargetIndex;
  } | null>(null);
  if (
    !syncedTarget ||
    syncedTarget.id !== initialTargetMemoryId ||
    syncedTarget.index !== initialTargetIndex
  ) {
    setSyncedTarget({ id: initialTargetMemoryId, index: initialTargetIndex });
    const targetId = resolveTargetMemoryId(
      initialTargetMemoryId,
      initialTargetIndex,
      effectiveMemories
    );
    if (targetId != null) {
      // On open, focusing the new empty card wins over the target.
      if (syncedTarget || !focusNewLine) {
        setFocusMemoryId(targetId);
      }
      if (highlightOnOpen) {
        setHighlightMemoryId(targetId);
      }
    }
  }

  const {
    searchQuery,
    setSearchQuery,
    filteredMemories,
    totalLineCount,
    canAddMemory,
    handleAddMemory,
    handleUpdateMemory,
    handleRemoveMemory,
    handleBlurMemory,
  } = useMemoryManager({
    memories: effectiveMemories,
    onSaveMemories: effectiveSave,
    onNotify: (message, type) => toast[type](message),
    initialEmptyMemoryId,
  });

  const onAddLine = () => {
    const id = handleAddMemory();
    if (id !== null) {
      setFocusMemoryId(id);
    }
  };

  return (
    <Modal open onOpenChange={(open) => !open && close?.()}>
      <Modal.Content width="sm" height="lg">
        <Modal.Header
          icon={SvgAddLines}
          title={t("title")}
          description={t("modal.description", { appName })}
          onClose={close}
        >
          <Section flexDirection="row" gap={2}>
            <InputTypeIn
              placeholder={t("modal.searchPlaceholder")}
              value={searchQuery}
              onChange={(e) => setSearchQuery(e.target.value)}
              icon="search"
            />
            <Button
              disabled={!canAddMemory}
              prominence="tertiary"
              onClick={onAddLine}
              rightIcon={SvgPlusCircle}
              title={
                !canAddMemory
                  ? t("addLineButton.maxReached", { count: MAX_MEMORY_COUNT })
                  : undefined
              }
            >
              {t("addLineButton.label")}
            </Button>
          </Section>
        </Modal.Header>

        <Modal.Body padding={2}>
          {filteredMemories.length === 0 ? (
            <Section alignItems="center" padding={8}>
              <Text font="secondary-body" color="text-03">
                {searchQuery.trim()
                  ? t("empty.noMatches")
                  : t("empty.getStarted")}
              </Text>
            </Section>
          ) : (
            <Section gap={2}>
              {filteredMemories.map(({ memory, originalIndex }) => (
                <Fragment key={memory.id}>
                  <MemoryItem
                    memory={memory}
                    originalIndex={originalIndex}
                    onUpdate={handleUpdateMemory}
                    onBlur={handleBlurMemory}
                    onRemove={handleRemoveMemory}
                    shouldFocus={memory.id === focusMemoryId}
                    onFocused={() => setFocusMemoryId(null)}
                    shouldHighlight={memory.id === highlightMemoryId}
                    onHighlighted={() => {
                      setHighlightMemoryId(null);
                    }}
                  />
                  {memory.isNew && (
                    <Divider paddingParallel={0} paddingPerpendicular={0} />
                  )}
                </Fragment>
              ))}
            </Section>
          )}
          <TextSeparator
            count={totalLineCount}
            text={t("lineCount.label", { count: totalLineCount })}
          />
        </Modal.Body>
      </Modal.Content>
    </Modal>
  );
}
