import React, { useMemo, useCallback } from "react";
import { useTranslations } from "next-intl";
import { STEP_ICONS } from "@/lib/timeline/icons";

import {
  PacketType,
  ResearchAgentPacket,
  ResearchAgentStart,
  IntermediateReportDelta,
  StopReason,
} from "@/app/app/services/streamingModels";
import {
  MessageRenderer,
  FullChatState,
  RenderType,
} from "@/lib/timeline/chat/message/messageComponents/types";
import { RunStep } from "@/lib/timeline/components/RunStep";
import {
  isGroupEndPacket,
  NestedCall,
} from "@/lib/timeline/chat/packetHelpers";
import {
  TimelineRendererComponent,
  TimelineRendererOutput,
} from "@/lib/timeline/chat/TimelineRendererComponent";
import { TimelineStepComposer } from "@/lib/timeline/chat/TimelineStepComposer";
import { runStatus } from "@/lib/timeline/chat/transformers";
import ExpandableTextDisplay from "@/refresh-components/texts/ExpandableTextDisplay";
import { Text } from "@opal/components";
import {
  processContent,
  useMarkdownComponents,
  renderMarkdown,
} from "@/lib/timeline/chat/message/messageComponents/markdownUtils";

// A nested call has no nested calls of its own.
const CALLS_OF_A_NESTED_CALL: NestedCall[] = [];

/**
 * ResearchAgentRenderer - Renders research agent steps in deep research
 *
 * Segregates packets by tool and uses RunStep + TimelineRendererComponent.
 *
 * RenderType modes:
 * - FULL: Shows all nested tool groups, research task, and report. Headers passed as `status` prop.
 *         Used when step is expanded in timeline.
 * - COMPACT: Shows only the latest active item (tool or report). Header passed as `status` prop.
 *            Used when step is collapsed in timeline, still wrapped in RunStep.
 * - HIGHLIGHT: Shows only the latest active item with header embedded directly in content.
 *              No RunStep wrapper. Used for parallel streaming preview.
 *              Nested tools are rendered with HIGHLIGHT mode recursively.
 */
export function ResearchAgentRenderer({
  packets,
  nestedCalls,
  state,
  onComplete,
  renderType,
  stopPacketSeen,
  stopReason,
  isLastStep = true,
  isHover = false,
  children,
}: React.ComponentProps<MessageRenderer<ResearchAgentPacket, FullChatState>>) {
  const t = useTranslations("chat.messages.timeline");

  // Extract the research task from the start packet
  const startPacket = packets.find(
    (p) => p.obj.type === PacketType.RESEARCH_AGENT_START
  );
  const researchTask = startPacket
    ? (startPacket.obj as ResearchAgentStart).research_task
    : "";

  // Filter nested tool groups based on renderType (COMPACT and HIGHLIGHT show only latest)
  const visibleNestedToolGroups = useMemo(() => {
    if (
      (renderType !== RenderType.COMPACT &&
        renderType !== RenderType.HIGHLIGHT) ||
      nestedCalls.length === 0
    ) {
      return nestedCalls;
    }
    // COMPACT/HIGHLIGHT mode: show only the latest group (last in sorted array)
    const latestGroup = nestedCalls[nestedCalls.length - 1];
    return latestGroup ? [latestGroup] : [];
  }, [renderType, nestedCalls]);

  const isComplete = packets.some(isGroupEndPacket);
  const userStopped = stopReason === StopReason.USER_CANCELLED;
  // The step has no row of its own: its task row says that it failed or was
  // stopped, and the rows under it show that it still runs.
  const stepStatus = runStatus(packets, stopPacketSeen, userStopped);

  // Determine if report is actively streaming
  const isReportStreaming = !isComplete && !stopPacketSeen;

  // Build report content from parent packets. Each report start begins the
  // report again: the step that writes the report can follow a step whose
  // text led into tool calls that could not run.
  const reportStart = packets.findLastIndex(
    (packet) => packet.obj.type === PacketType.INTERMEDIATE_REPORT_START
  );
  const fullReportContent = packets
    .slice(reportStart + 1)
    .map((packet) => {
      if (packet.obj.type === PacketType.INTERMEDIATE_REPORT_DELTA) {
        return (packet.obj as IntermediateReportDelta).content;
      }
      return "";
    })
    .join("");

  // Condensed modes: show only the currently active/streaming section
  const isCompact = renderType === RenderType.COMPACT;
  const isHighlight = renderType === RenderType.HIGHLIGHT;
  const isCondensedMode = isCompact || isHighlight;
  // Report takes priority if it has content (means tools are done, report is streaming)
  const showOnlyReport =
    isCondensedMode && fullReportContent && visibleNestedToolGroups.length > 0;
  const showOnlyTools =
    isCondensedMode && !fullReportContent && visibleNestedToolGroups.length > 0;

  const processedReportContent = useMemo(
    () => processContent(fullReportContent),
    [fullReportContent]
  );

  // Get markdown components for rendering (stable across renders)
  const markdownComponents = useMarkdownComponents(
    state,
    "main-ui-body",
    "text-03"
  );

  // Stable callbacks to avoid creating new functions on every render
  // renderReport renders the processed content
  // Uses pre-computed processedReportContent since ExpandableTextDisplay
  // passes the same fullReportContent that we processed above
  // Parameters are required by ExpandableTextDisplay interface but we use
  // the pre-processed content
  const renderReport = useCallback(
    (_content: string, _isExpanded?: boolean) =>
      renderMarkdown(
        processedReportContent,
        markdownComponents,
        "text-text-03 font-main-ui-body"
      ),
    [processedReportContent, markdownComponents]
  );

  // HIGHLIGHT mode: return raw content with header embedded in content
  if (isHighlight) {
    if (showOnlyReport) {
      return children([
        {
          icon: null,
          status: null,
          content: (
            <div className="flex flex-col ps-(--timeline-common-text-padding)">
              <div className="mb-1">
                <Text as="p" font="main-ui-muted" color="text-04">
                  {t("researchAgent.report.title")}
                </Text>
              </div>
              <ExpandableTextDisplay
                title={t("researchAgent.report.title")}
                content={fullReportContent}
                maxLines={5}
                renderContent={renderReport}
                isStreaming={isReportStreaming}
              />
            </div>
          ),
          supportsCollapsible: true,
          timelineLayout: "content",
        },
      ]);
    }

    if (showOnlyTools) {
      const latestGroup = visibleNestedToolGroups[0];
      if (latestGroup) {
        return children([
          {
            icon: null,
            status: null,
            content: (
              <TimelineRendererComponent
                key={latestGroup.subTurnIndex}
                packets={latestGroup.packets}
                nestedCalls={CALLS_OF_A_NESTED_CALL}
                chatState={state}
                animate={!stopPacketSeen && !latestGroup.complete}
                stopPacketSeen={stopPacketSeen}
                defaultExpanded={false}
                renderTypeOverride={RenderType.HIGHLIGHT}
                isLastStep={true}
                isHover={isHover}
              >
                {(results: TimelineRendererOutput) => (
                  <>
                    {results.map((result, index) => (
                      <React.Fragment key={index}>
                        {result.content}
                      </React.Fragment>
                    ))}
                  </>
                )}
              </TimelineRendererComponent>
            ),
            supportsCollapsible: true,
            timelineLayout: "content",
          },
        ]);
      }
    }

    // Fallback: research task with header embedded
    if (researchTask) {
      return children([
        {
          icon: null,
          status: null,
          content: (
            <div className="flex flex-col ps-(--timeline-common-text-padding)">
              <Text as="p" font="main-ui-muted" color="text-04">
                {t("researchAgent.task.title")}
              </Text>
              <Text as="p" font="main-ui-muted" color="text-03">
                {researchTask}
              </Text>
            </div>
          ),
          supportsCollapsible: true,
          timelineLayout: "content",
        },
      ]);
    }

    return children([
      {
        icon: null,
        status: null,
        content: null,
        supportsCollapsible: true,
        timelineLayout: "content",
      },
    ]);
  }

  const researchAgentContent = (
    <div className="flex flex-col">
      {/* Research Task - hidden in compact mode when tools/report are active */}
      {researchTask && !showOnlyReport && !showOnlyTools && (
        <RunStep
          status={stepStatus === "streaming" ? "done" : stepStatus}
          icon={STEP_ICONS.thinking}
          title={t("researchAgent.task.title")}
          defaultExpanded
          body={
            <Text as="p" font="main-ui-muted" color="text-02">
              {researchTask}
            </Text>
          }
        />
      )}

      {/* Nested tool calls - hidden when report is streaming in compact mode */}
      {!showOnlyReport &&
        visibleNestedToolGroups.map((group, index) => {
          const isLastNestedStep =
            !stopPacketSeen &&
            index === visibleNestedToolGroups.length - 1 &&
            !fullReportContent &&
            !isComplete;

          return (
            <TimelineRendererComponent
              key={group.subTurnIndex}
              packets={group.packets}
              nestedCalls={CALLS_OF_A_NESTED_CALL}
              chatState={state}
              animate={!stopPacketSeen && !group.complete}
              stopPacketSeen={stopPacketSeen}
              defaultExpanded={true}
              isLastStep={isLastNestedStep}
              isHover={isHover}
            >
              {(results: TimelineRendererOutput) => (
                <TimelineStepComposer
                  results={results}
                  // A call the agent left open ended with the agent.
                  status={runStatus(
                    group.packets,
                    stopPacketSeen || isComplete,
                    userStopped
                  )}
                />
              )}
            </TimelineRendererComponent>
          );
        })}

      {/* Intermediate report - hidden when tools are active in compact mode */}
      {fullReportContent && !showOnlyTools && (
        <RunStep
          status={isReportStreaming ? "streaming" : "done"}
          icon={STEP_ICONS.agent}
          title={t("researchAgent.report.title")}
          defaultExpanded
          body={
            <ExpandableTextDisplay
              title={t("researchAgent.report.title")}
              content={fullReportContent}
              renderContent={renderReport}
              isStreaming={isReportStreaming}
            />
          }
        />
      )}
    </div>
  );

  // Return simplified result (no icon, no status)
  return children([
    {
      icon: null,
      status: null,
      content: researchAgentContent,
      supportsCollapsible: true,
      timelineLayout: "content",
    },
  ]);
}
