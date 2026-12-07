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
export const ResearchAgentRenderer: MessageRenderer<
  ResearchAgentPacket,
  FullChatState
> = ({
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
}) => {
  const t = useTranslations("chat.messages.timeline");

  const startPacket = packets.find(
    (p) => p.obj.type === PacketType.RESEARCH_AGENT_START
  );
  const researchTask = startPacket
    ? (startPacket.obj as ResearchAgentStart).research_task
    : "";

  const visibleNestedToolGroups = useMemo(() => {
    if (
      (renderType !== RenderType.COMPACT &&
        renderType !== RenderType.HIGHLIGHT) ||
      nestedCalls.length === 0
    ) {
      return nestedCalls;
    }
    const latestGroup = nestedCalls[nestedCalls.length - 1];
    return latestGroup ? [latestGroup] : [];
  }, [renderType, nestedCalls]);

  const isComplete = packets.some(isGroupEndPacket);
  const userStopped = stopReason === StopReason.USER_CANCELLED;
  const stepStatus = runStatus(packets, stopPacketSeen, userStopped);

  const isReportStreaming = !isComplete && !stopPacketSeen;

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

  const isCompact = renderType === RenderType.COMPACT;
  const isHighlight = renderType === RenderType.HIGHLIGHT;
  const isCondensedMode = isCompact || isHighlight;
  const showOnlyReport =
    isCondensedMode && fullReportContent && visibleNestedToolGroups.length > 0;
  const showOnlyTools =
    isCondensedMode && !fullReportContent && visibleNestedToolGroups.length > 0;

  const processedReportContent = useMemo(
    () => processContent(fullReportContent),
    [fullReportContent]
  );

  const markdownComponents = useMarkdownComponents(
    state,
    "main-ui-body",
    "text-03"
  );

  const renderReport = useCallback(
    (_content: string, _isExpanded?: boolean) =>
      renderMarkdown(
        processedReportContent,
        markdownComponents,
        "text-text-03 font-main-ui-body"
      ),
    [processedReportContent, markdownComponents]
  );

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

  return children([
    {
      icon: null,
      status: null,
      content: researchAgentContent,
      supportsCollapsible: true,
      timelineLayout: "content",
    },
  ]);
};
