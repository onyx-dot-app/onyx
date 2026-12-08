import React from "react";
import { RetrievalBody } from "@/lib/timeline/components/bodies/RetrievalBody";
import { useTranslations } from "next-intl";
import { SvgSearch } from "@opal/icons";
import { STEP_ICONS } from "@/lib/timeline/icons";
import { SearchToolPacket } from "@/app/app/services/streamingModels";
import {
  MessageRenderer,
  RenderType,
} from "@/lib/timeline/chat/message/messageComponents/types";
import { ValidSources } from "@/lib/connectors/types/source";
import {
  SearchChipList,
  SourceInfo,
} from "@/lib/timeline/components/bodies/SearchChipList";
import {
  constructCurrentSearchState,
  INITIAL_QUERIES_TO_SHOW,
  QUERIES_PER_EXPANSION,
} from "./searchStateUtils";
import { Text } from "@opal/components";

const queryToSourceInfo = (query: string, index: number): SourceInfo => ({
  id: `query-${index}`,
  title: query,
  sourceType: ValidSources.Web,
  icon: SvgSearch,
});

/**
 * WebSearchToolRenderer - Renders web search tool execution steps
 *
 * Only shows queries - results are handled by the fetch tool.
 *
 * RenderType modes:
 * - FULL: Shows queries timeline step. Used when step is expanded in timeline.
 * - HIGHLIGHT: Shows queries with header embedded directly in content.
 *              No RunStep wrapper. Used for parallel streaming preview.
 * - INLINE: Shows queries for collapsed streaming view.
 */
export function WebSearchToolRenderer({
  packets,
  onComplete,
  animate,
  stopPacketSeen,
  renderType,
  children,
}: React.ComponentProps<MessageRenderer<SearchToolPacket, {}>>) {
  const t = useTranslations("chat.messages.timeline");
  const searchState = constructCurrentSearchState(packets);
  const { queries } = searchState;

  const isHighlight = renderType === RenderType.HIGHLIGHT;
  const isInline = renderType === RenderType.INLINE;

  const queriesHeader = t("webSearch.searching.status");
  const queriesDoneHeader = t("webSearch.searched.status");

  if (queries.length === 0) {
    return children([
      {
        icon: STEP_ICONS.webSearch,
        status: queriesHeader,
        doneStatus: queriesDoneHeader,
        // Nothing to open until the first query arrives.
        content: null,
        supportsCollapsible: false,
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
        supportsCollapsible: false,
        timelineLayout: "content",
        content: (
          <div className="flex flex-col">
            <div className="mb-1">
              <Text as="p" font="main-ui-muted" color="text-04">
                {queriesHeader}
              </Text>
            </div>
            <SearchChipList
              items={queries}
              initialCount={INITIAL_QUERIES_TO_SHOW}
              expansionCount={QUERIES_PER_EXPANSION}
              getKey={(_, index) => index}
              toSourceInfo={queryToSourceInfo}
              showDetailsCard={false}
              isQuery={true}
            />
          </div>
        ),
      },
    ]);
  }

  // INLINE mode: show queries for collapsed streaming view
  if (isInline) {
    return children([
      {
        icon: null,
        status: queriesHeader,
        supportsCollapsible: false,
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

  // FULL mode: return queries timeline step; the fetch step reads results
  return children([
    {
      icon: STEP_ICONS.webSearch,
      status: queriesHeader,
      doneStatus: queriesDoneHeader,
      content: (
        <RetrievalBody
          queries={queries}
          results={null}
          isComplete={stopPacketSeen}
        />
      ),
      supportsCollapsible: false,
      timelineLayout: "timeline",
    },
  ]);
}
