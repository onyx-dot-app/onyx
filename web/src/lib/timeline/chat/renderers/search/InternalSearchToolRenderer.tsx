import { useLocale, useTranslations } from "next-intl";
import { STEP_ICONS } from "@/lib/timeline/icons";
import { SearchToolPacket } from "@/app/app/services/streamingModels";
import {
  MessageRenderer,
  RenderType,
} from "@/lib/timeline/chat/message/messageComponents/types";
import { OnyxDocument } from "@/lib/search/types";
import {
  SearchChipList,
  SourceInfo,
} from "@/lib/timeline/components/bodies/SearchChipList";
import {
  RetrievalBody,
  queryToSourceInfo,
} from "@/lib/timeline/components/bodies/RetrievalBody";
import {
  formatSearchHeader,
  constructCurrentSearchState,
  INITIAL_QUERIES_TO_SHOW,
  QUERIES_PER_EXPANSION,
  INITIAL_RESULTS_TO_SHOW,
  RESULTS_PER_EXPANSION,
  getMetadataTags,
} from "./searchStateUtils";
import { Text } from "@opal/components";

const resultToSourceInfo = (doc: OnyxDocument): SourceInfo => ({
  id: doc.document_id,
  title: doc.semantic_identifier || "",
  sourceType: doc.source_type,
  sourceUrl: doc.link,
  description: doc.blurb,
  metadata: {
    date: doc.updated_at || undefined,
    tags: getMetadataTags(doc.metadata),
  },
});

/**
 * InternalSearchToolRenderer - Renders internal document search tool execution steps
 *
 * RenderType modes:
 * - FULL: Shows 1 combined timeline step (queries + results together).
 *         Used when step is expanded in timeline.
 * - COMPACT: Shows only results (no queries). Header passed as `status` prop.
 *            Used when step is collapsed in timeline, still wrapped in RunStep.
 * - HIGHLIGHT: Shows only results with header embedded directly in content.
 *              No RunStep wrapper. Used for parallel streaming preview.
 * - INLINE: Phase-based (queries -> results) for collapsed streaming view.
 */
export function InternalSearchToolRenderer({
  packets,
  onComplete,
  animate,
  stopPacketSeen,
  renderType,
  children,
}: React.ComponentProps<MessageRenderer<SearchToolPacket, {}>>) {
  const t = useTranslations("chat.messages.timeline");
  const locale = useLocale();
  const searchState = constructCurrentSearchState(packets);
  const { queries, results, sourceFilters, timeFilter, isComplete } =
    searchState;

  const isCompact = renderType === RenderType.COMPACT;
  const isHighlight = renderType === RenderType.HIGHLIGHT;
  const isInline = renderType === RenderType.INLINE;

  const hasResults = results.length > 0;

  const queriesHeader = formatSearchHeader(
    sourceFilters,
    timeFilter,
    t,
    locale
  );
  const queriesDoneHeader = formatSearchHeader(
    sourceFilters,
    timeFilter,
    t,
    locale,
    true
  );

  if (queries.length === 0) {
    return children([
      {
        icon: STEP_ICONS.search,
        status: queriesHeader,
        doneStatus: queriesDoneHeader,
        // Nothing to open until the first query arrives.
        content: null,
        supportsCollapsible: true,
        timelineLayout: "timeline",
      },
    ]);
  }

  // HIGHLIGHT mode: header embedded in content, no RunStep
  if (isHighlight) {
    return children([
      {
        icon: null,
        status: null,
        supportsCollapsible: true,
        timelineLayout: "content",
        content: (
          <div className="flex flex-col">
            <div className="mb-1">
              <Text as="p" font="main-ui-muted" color="text-04">
                {queriesHeader}
              </Text>
            </div>
            <SearchChipList
              items={results}
              initialCount={INITIAL_RESULTS_TO_SHOW}
              expansionCount={RESULTS_PER_EXPANSION}
              getKey={(doc: OnyxDocument, index: number) =>
                doc.document_id ?? `result-${index}`
              }
              toSourceInfo={(doc: OnyxDocument) => resultToSourceInfo(doc)}
              onClick={(doc: OnyxDocument) => {
                if (doc.link) {
                  window.open(doc.link, "_blank", "noopener,noreferrer");
                }
              }}
              emptyState={
                isComplete ? (
                  <Text as="p" font="main-ui-muted" color="text-04">
                    {t("internalSearch.noResults.text")}
                  </Text>
                ) : undefined
              }
            />
          </div>
        ),
      },
    ]);
  }

  // INLINE mode: dynamic phase-based content for collapsed streaming view
  if (isInline) {
    // Querying phase: show queries
    if (!hasResults) {
      return children([
        {
          icon: null,
          status: queriesHeader,
          supportsCollapsible: true,
          timelineLayout: "content",
          content: (
            <SearchChipList
              items={queries}
              initialCount={INITIAL_QUERIES_TO_SHOW}
              expansionCount={QUERIES_PER_EXPANSION}
              getKey={(_, index) => index}
              toSourceInfo={queryToSourceInfo}
              showDetailsCard={false}
              isQuery={true}
            />
          ),
        },
      ]);
    }

    // Reading phase: show results
    return children([
      {
        icon: null,
        status: t("internalSearch.reading.status"),
        supportsCollapsible: true,
        timelineLayout: "content",
        content: (
          <SearchChipList
            items={results}
            initialCount={INITIAL_RESULTS_TO_SHOW}
            expansionCount={RESULTS_PER_EXPANSION}
            getKey={(doc: OnyxDocument, index: number) =>
              doc.document_id ?? `result-${index}`
            }
            toSourceInfo={(doc: OnyxDocument) => resultToSourceInfo(doc)}
            onClick={(doc: OnyxDocument) => {
              if (doc.link) {
                window.open(doc.link, "_blank", "noopener,noreferrer");
              }
            }}
            emptyState={
              isComplete ? (
                <Text as="p" font="main-ui-muted" color="text-04">
                  {t("internalSearch.noResults.text")}
                </Text>
              ) : undefined
            }
          />
        ),
      },
    ]);
  }

  // FULL and COMPACT modes: single combined step (queries + results together)
  return children([
    {
      icon: STEP_ICONS.search,
      status: queriesHeader,
      doneStatus: queriesDoneHeader,
      supportsCollapsible: true,
      timelineLayout: "timeline",
      content: (
        <RetrievalBody
          queries={queries}
          results={results.map(resultToSourceInfo)}
          isComplete={isComplete}
          compact={isCompact}
        />
      ),
    },
  ]);
}
