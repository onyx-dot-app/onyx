import React, { JSX, useState } from "react";
import { useTranslations } from "next-intl";
import { SourceTag, SourceInfo } from "@/refresh-components/buttons/source-tag";
import { cn } from "@opal/utils";

export type { SourceInfo };

const ANIMATION_DELAY_MS = 30;

export interface SearchChipListProps<T> {
  items: T[];
  initialCount: number;
  expansionCount: number;
  getKey: (item: T, index: number) => string | number;
  toSourceInfo: (item: T, index: number) => SourceInfo;
  onClick?: (item: T) => void;
  emptyState?: React.ReactNode;
  className?: string;
  showDetailsCard?: boolean;
  isQuery?: boolean;
}

type DisplayEntry<T> =
  | { type: "chip"; item: T; index: number }
  | { type: "more"; batchId: number };

export function SearchChipList<T>({
  items,
  initialCount,
  expansionCount,
  getKey,
  toSourceInfo,
  onClick,
  emptyState,
  className = "",
  showDetailsCard,
  isQuery,
}: SearchChipListProps<T>): JSX.Element {
  const t = useTranslations("chat.messages.timeline");
  const [visibleCount, setVisibleCount] = useState(initialCount);

  const getEntryKey = (entry: DisplayEntry<T>): string => {
    if (entry.type === "more") return `more-button`;
    return String(getKey(entry.item, entry.index));
  };

  const effectiveCount = Math.min(visibleCount, items.length);

  const displayList: DisplayEntry<T>[] = items
    .slice(0, effectiveCount)
    .map((item, i) => ({ type: "chip" as const, item, index: i }));
  if (effectiveCount < items.length) {
    displayList.push({ type: "more", batchId: 0 });
  }

  const chipCount = effectiveCount;
  const remainingCount = items.length - chipCount;
  const remainingItems = items.slice(chipCount);

  const handleShowMore = () => {
    setVisibleCount((prev) => prev + expansionCount);
  };

  // Keys from earlier lists do not animate again. Only a key that the list
  // gains animates, and it keeps its class until the list changes.
  const keys = displayList.map(getEntryKey);
  const [shownKeys, setShownKeys] = useState<{
    keys: string[];
    earlier: Set<string>;
  }>(() => ({ keys, earlier: new Set() }));
  if (
    shownKeys.keys.length !== keys.length ||
    shownKeys.keys.some((key, i) => key !== keys[i])
  ) {
    setShownKeys({
      keys,
      earlier: new Set([...shownKeys.earlier, ...shownKeys.keys]),
    });
  }

  const entries: {
    entry: DisplayEntry<T>;
    key: string;
    isNew: boolean;
    delay: number;
  }[] = [];
  let newItemCounter = 0;
  for (const entry of displayList) {
    const key = getEntryKey(entry);
    const isNew = !shownKeys.earlier.has(key);
    const delay = isNew ? newItemCounter++ * ANIMATION_DELAY_MS : 0;
    entries.push({ entry, key, isNew, delay });
  }

  return (
    <div className={cn("flex flex-wrap gap-x-2 gap-y-2", className)}>
      {entries.map(({ entry, key, isNew, delay }) => {
        return (
          <div
            key={key}
            className={cn("text-xs min-w-0 max-w-full", {
              "animate-in fade-in slide-in-from-left-2 rtl:slide-in-from-right-2 duration-150":
                isNew,
            })}
            style={
              isNew
                ? {
                    animationDelay: `${delay}ms`,
                    animationFillMode: "backwards",
                  }
                : undefined
            }
          >
            {entry.type === "chip" ? (
              <SourceTag
                displayName={toSourceInfo(entry.item, entry.index).title}
                sources={[toSourceInfo(entry.item, entry.index)]}
                onSourceClick={onClick ? () => onClick(entry.item) : undefined}
                showDetailsCard={showDetailsCard}
                isQuery={isQuery}
                tooltipText={
                  isQuery ? t("searchChips.viewFullQuery.tooltip") : undefined
                }
              />
            ) : (
              <SourceTag
                displayName={t("searchChips.showMore.label", {
                  count: remainingCount,
                })}
                sources={remainingItems.map((item, i) =>
                  toSourceInfo(item, chipCount + i)
                )}
                onSourceClick={() => handleShowMore()}
                showDetailsCard={showDetailsCard}
                isQuery={isQuery}
                isMore={isQuery}
              />
            )}
          </div>
        );
      })}

      {items.length === 0 && emptyState}
    </div>
  );
}
