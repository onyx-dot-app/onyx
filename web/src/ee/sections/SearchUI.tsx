"use client";

import { IconLoader } from "@opal/loaders";
import { getSourceMetadata } from "@/lib/connectors/utils";
import { useEffect, useMemo, useRef, useState } from "react";
import { useFormatter, useTranslations } from "next-intl";
import { BaseFilters, MinimalOnyxDocument } from "@/lib/search/types";
import SearchCard from "@/ee/sections/SearchCard";
import { Divider, Pagination, Text } from "@opal/components";
import { EmptyMessageCard } from "@opal/components";
import { IllustrationContent, toast, Section } from "@opal/layouts";
import SvgNoResult from "@opal/illustrations/no-result";
import { Tag } from "@/lib/types";
import { ValidSources } from "@/lib/connectors/types/source";
import {
  countDocumentsBySource,
  documentMatchesAnySource,
} from "@/lib/search/utils";
import { getTimeFilterDate, TimeFilter } from "@opal/time";
import { useTags } from "@/lib/searchFilters/hooks";
import { SourceIcon } from "@/components/SourceIcon";
import { Dropdown, SelectButton, LineItemButton } from "@opal/components";
import { SvgClock, SvgTag } from "@opal/icons";
import { useQueryController } from "@/providers/QueryControllerProvider";
import { cn } from "@opal/utils";

// ============================================================================
// Types
// ============================================================================

export interface SearchResultsProps {
  /** Callback when a document is clicked */
  onDocumentClick: (doc: MinimalOnyxDocument) => void;
}

// ============================================================================
// Constants
// ============================================================================

const RESULTS_PER_PAGE = 20;

export default function SearchUI({ onDocumentClick }: SearchResultsProps) {
  const t = useTranslations("admin.search");
  const format = useFormatter();

  const timeFilterOptions: { value: TimeFilter; label: string }[] = [
    { value: "day", label: t("timeFilter.day.label") },
    { value: "week", label: t("timeFilter.week.label") },
    { value: "month", label: t("timeFilter.month.label") },
    { value: "year", label: t("timeFilter.year.label") },
  ];

  // Available tags from backend
  const { tags: availableTags } = useTags();
  const {
    state,
    searchResults: results,
    llmSelectedDocIds,
    error,
    refineSearch: onRefineSearch,
  } = useQueryController();

  const prevErrorRef = useRef<string | null>(null);

  // Show a toast notification when a new error occurs
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- raises a toast in the global toast store for each new search error while the results show
  useEffect(() => {
    if (error && error !== prevErrorRef.current) {
      toast.error(error);
    }
    prevErrorRef.current = error;
  }, [error]);

  // Filter state
  const [selectedSources, setSelectedSources] = useState<ValidSources[]>([]);
  const [timeFilter, setTimeFilter] = useState<TimeFilter | null>(null);
  const [timeFilterOpen, setTimeFilterOpen] = useState(false);
  const [selectedTags, setSelectedTags] = useState<Tag[]>([]);
  const [tagFilterOpen, setTagFilterOpen] = useState(false);

  // Pagination state
  const [currentPage, setCurrentPage] = useState(1);

  // JSON, so a key or value holding "=" cannot collide with another pair.
  const tagKey = (tag: Tag) => JSON.stringify([tag.tag_key, tag.tag_value]);
  const selectedTagKeys = new Set(selectedTags.map(tagKey));

  // Build the combined server-side filters from current state
  const buildFilters = (
    overrides: { time?: TimeFilter | null; tags?: Tag[] } = {}
  ): BaseFilters => {
    const time = overrides.time !== undefined ? overrides.time : timeFilter;
    const tags = overrides.tags !== undefined ? overrides.tags : selectedTags;
    const cutoff = time ? getTimeFilterDate(time) : null;
    return {
      updated_at_range: cutoff
        ? { start: cutoff.toISOString(), end: null }
        : null,
      tags:
        tags.length > 0
          ? tags.map((t) => ({ tag_key: t.tag_key, tag_value: t.tag_value }))
          : null,
    };
  };

  // Reset source filter and pagination when results change
  const [syncedResults, setSyncedResults] = useState(results);
  if (syncedResults !== results) {
    setSyncedResults(results);
    setSelectedSources([]);
    setCurrentPage(1);
  }

  // Create a set for fast lookup of LLM-selected docs
  const llmSelectedSet = useMemo(
    () => new Set(llmSelectedDocIds ?? []),
    [llmSelectedDocIds]
  );

  // Filter and sort results
  const filteredAndSortedResults = useMemo(() => {
    const filtered = results.filter((doc) =>
      documentMatchesAnySource(doc, selectedSources)
    );

    // Sort: LLM-selected first, then by score
    return filtered.sort((a, b) => {
      const aSelected = llmSelectedSet.has(a.document_id);
      const bSelected = llmSelectedSet.has(b.document_id);

      if (aSelected && !bSelected) return -1;
      if (!aSelected && bSelected) return 1;

      return (b.score ?? 0) - (a.score ?? 0);
    });
  }, [results, selectedSources, llmSelectedSet]);

  // Pagination
  const totalPages = Math.max(
    1,
    Math.ceil(filteredAndSortedResults.length / RESULTS_PER_PAGE)
  );
  const paginatedResults = useMemo(() => {
    const start = (currentPage - 1) * RESULTS_PER_PAGE;
    return filteredAndSortedResults.slice(start, start + RESULTS_PER_PAGE);
  }, [filteredAndSortedResults, currentPage]);

  // Extract unique sources with metadata for the source filter
  const sourcesWithMeta = useMemo(() => {
    return Array.from(countDocumentsBySource(results).entries())
      .map(([source, count]) => ({
        source,
        meta: getSourceMetadata(source),
        count,
      }))
      .sort((a, b) => b.count - a.count);
  }, [results]);

  const handleSourceToggle = (source: ValidSources) => {
    setCurrentPage(1);
    if (selectedSources.includes(source)) {
      setSelectedSources(selectedSources.filter((s) => s !== source));
    } else {
      setSelectedSources([...selectedSources, source]);
    }
  };

  const showEmpty = !error && results.length === 0;

  // Show a centered spinner while search is in-flight (after all hooks)
  if (state.phase === "searching") {
    return (
      <div className="flex-1 min-h-0 w-full flex items-center justify-center">
        <IconLoader />
      </div>
    );
  }

  return (
    <div className="flex-1 min-h-0 w-full flex flex-col gap-3">
      {/* ── Top row: Filters + Result count ── */}
      <div className="shrink-0 flex flex-row gap-x-4">
        <div
          className={cn(
            "flex flex-col justify-end gap-3",
            showEmpty ? "flex-1" : "flex-3"
          )}
        >
          <div className="flex flex-row gap-2">
            {/* Time filter */}
            <Dropdown open={timeFilterOpen} onOpenChange={setTimeFilterOpen}>
              <Dropdown.Trigger asChild>
                <SelectButton
                  variant="select-filter"
                  chevron
                  labelFont="main-ui-action"
                  icon={SvgClock}
                  state={timeFilter ? "selected" : "empty"}
                  onClear={() => {
                    setTimeFilter(null);
                    onRefineSearch(buildFilters({ time: null }));
                  }}
                >
                  {timeFilterOptions.find((o) => o.value === timeFilter)
                    ?.label ?? t("timeFilter.all.label")}
                </SelectButton>
              </Dropdown.Trigger>
              <Dropdown.Data
                label={t("timeFilter.all.label")}
                value={timeFilter ?? ""}
                onSelect={(option) => {
                  const next = timeFilterOptions.find(
                    (o) => o.value === option.value
                  );
                  if (!next) return;
                  setTimeFilter(next.value);
                  onRefineSearch(buildFilters({ time: next.value }));
                }}
                items={timeFilterOptions.map((opt) => ({
                  kind: "option",
                  value: opt.value,
                  icon: SvgClock,
                  title: opt.label,
                }))}
              />
            </Dropdown>

            {/* Tag filter */}
            <Dropdown open={tagFilterOpen} onOpenChange={setTagFilterOpen}>
              <Dropdown.Trigger asChild>
                <SelectButton
                  variant="select-filter"
                  chevron
                  labelFont="main-ui-action"
                  icon={SvgTag}
                  state={selectedTags.length > 0 ? "selected" : "empty"}
                  onClear={() => {
                    setSelectedTags([]);
                    onRefineSearch(buildFilters({ tags: [] }));
                  }}
                >
                  {selectedTags.length > 0
                    ? t("tagFilter.count.label", {
                        count: selectedTags.length,
                      })
                    : t("tagFilter.empty.label")}
                </SelectButton>
              </Dropdown.Trigger>
              <Dropdown.Data
                label={t("tagFilter.empty.label")}
                search={{ placeholder: t("tagFilter.search.placeholder") }}
                values={selectedTagKeys}
                onSelect={(option) => {
                  const tag = availableTags.find(
                    (candidate) => tagKey(candidate) === option.value
                  );
                  if (!tag) return;
                  const next = selectedTagKeys.has(option.value)
                    ? selectedTags.filter(
                        (candidate) => tagKey(candidate) !== option.value
                      )
                    : [...selectedTags, tag];
                  setSelectedTags(next);
                  onRefineSearch(buildFilters({ tags: next }));
                }}
                items={availableTags.map((tag) => ({
                  kind: "option",
                  value: tagKey(tag),
                  keywords: [
                    tag.tag_key,
                    `${tag.tag_key} ${tag.tag_value}`,
                    `${tag.tag_key}=${tag.tag_value}`,
                  ],
                  icon: SvgTag,
                  title: tag.tag_value,
                }))}
              />
            </Dropdown>
          </div>

          <Divider paddingParallel={0} paddingPerpendicular={0} />
        </div>

        {!showEmpty && (
          <div className="flex-1 flex flex-col justify-end gap-3">
            <Section alignItems="start">
              <Text font="main-ui-muted" color="text-03">
                {t("results.count.label", { count: results.length })}
              </Text>
            </Section>

            <Divider paddingParallel={0} paddingPerpendicular={0} />
          </div>
        )}
      </div>

      {/* ── Middle row: Results + Source filter ── */}
      <div className="flex-1 min-h-0 flex flex-row gap-x-4">
        <div
          className={cn(
            "min-h-0 overflow-y-scroll flex flex-col gap-2",
            showEmpty ? "flex-1 justify-center" : "flex-3"
          )}
        >
          {error ? (
            <EmptyMessageCard
              sizePreset="main-ui"
              title={t("results.failed.title")}
              description={error}
            />
          ) : paginatedResults.length > 0 ? (
            <>
              {paginatedResults.map((doc) => (
                <div
                  key={`${doc.document_id}-${doc.chunk_ind}`}
                  className="shrink-0"
                >
                  <SearchCard
                    document={doc}
                    isLlmSelected={llmSelectedSet.has(doc.document_id)}
                    onDocumentClick={onDocumentClick}
                  />
                </div>
              ))}
            </>
          ) : (
            <IllustrationContent
              illustration={SvgNoResult}
              title={t("results.empty.title")}
              description={t("results.empty.description")}
            />
          )}
        </div>

        {!showEmpty && (
          <div className="flex-1 min-h-0 overflow-y-auto flex flex-col gap-4 px-1">
            <Section gap={1} height="fit">
              {sourcesWithMeta.map(({ source, meta, count }) => (
                <LineItemButton
                  font="main-ui-action"
                  key={source}
                  icon={(props) => (
                    <SourceIcon sourceType={source} iconSize={16} {...props} />
                  )}
                  onClick={() => handleSourceToggle(source)}
                  state={
                    selectedSources.includes(source) ? "selected" : "empty"
                  }
                  title={meta.displayName}
                  selectVariant="select-heavy"
                  rightChildren={
                    <Text color="text-03">{format.number(count)}</Text>
                  }
                />
              ))}
            </Section>
          </div>
        )}
      </div>

      {/* ── Bottom row: Pagination ── */}
      {!showEmpty && (
        <Section height="fit">
          <Pagination
            currentPage={currentPage}
            totalPages={totalPages}
            onChange={setCurrentPage}
          />
        </Section>
      )}
    </div>
  );
}
