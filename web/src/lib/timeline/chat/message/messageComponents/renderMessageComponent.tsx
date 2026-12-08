import React, { JSX, memo } from "react";
import {
  ChatPacket,
  isCodeInterpreterToolType,
  IMAGE_GENERATION_TOOL_TYPE,
  Packet,
  PacketType,
  PostgresToolStart,
  ReasoningPacket,
  SearchToolStart,
  StopReason,
  ToolCallArgumentDelta,
} from "@/app/app/services/streamingModels";
import {
  FullChatState,
  MessageRenderer,
  RenderType,
  RendererOutput,
} from "@/lib/timeline/chat/message/messageComponents/types";
import { MessageTextRenderer } from "@/lib/timeline/chat/message/messageComponents/renderers/MessageTextRenderer";
import { ImageToolRenderer } from "@/lib/timeline/chat/message/messageComponents/renderers/ImageToolRenderer";
import { PythonToolRenderer } from "@/lib/timeline/chat/renderers/code/PythonToolRenderer";
import { CodeModeRenderer } from "@/lib/timeline/chat/renderers/code/CodeModeRenderer";
import {
  isCodeModePacket,
  NestedCall,
} from "@/lib/timeline/chat/packetHelpers";
import { ReasoningRenderer } from "@/lib/timeline/chat/renderers/reasoning/ReasoningRenderer";
import CustomToolRenderer from "@/lib/timeline/chat/message/messageComponents/renderers/CustomToolRenderer";
import { AgentToolRenderer } from "@/lib/timeline/chat/renderers/agent/AgentToolRenderer";
import {
  isAgentToolPacket,
  isSpawnPacket,
} from "@/lib/timeline/chat/renderers/agent/agentTools";
import AgentGroupRenderer from "@/lib/timeline/chat/renderers/agent/AgentGroupRenderer";
import {
  isSkillToolPacket,
  isSkillListCall,
  SkillToolRenderer,
} from "@/lib/timeline/chat/renderers/skill/SkillToolRenderer";
import { ExecToolRenderer } from "@/lib/timeline/chat/renderers/sandbox/ExecToolRenderer";
import { ApplyPatchToolRenderer } from "@/lib/timeline/chat/renderers/sandbox/ApplyPatchToolRenderer";
import { PublishFilesToolRenderer } from "@/lib/timeline/chat/renderers/sandbox/PublishFilesToolRenderer";
import {
  BrowserToolRenderer,
  isBrowserToolPacket,
} from "@/lib/timeline/chat/renderers/sandbox/BrowserToolRenderer";
import {
  isScheduleToolPacket,
  ScheduledTaskToolRenderer,
} from "@/lib/timeline/chat/renderers/scheduledTasks/ScheduledTaskToolRenderer";
import { FileReaderToolRenderer } from "@/lib/timeline/chat/renderers/filereader/FileReaderToolRenderer";
import { FetchToolRenderer } from "@/lib/timeline/chat/renderers/fetch/FetchToolRenderer";
import { MemoryToolRenderer } from "@/lib/timeline/chat/renderers/memory/MemoryToolRenderer";
import { PostgresToolRenderer } from "@/lib/timeline/chat/renderers/postgres/PostgresToolRenderer";
import { isChatHistoryQuery } from "@/lib/timeline/chat/renderers/postgres/postgresQueryChips";
import { DeepResearchPlanRenderer } from "@/lib/timeline/chat/renderers/deepresearch/DeepResearchPlanRenderer";
import { ResearchAgentRenderer } from "@/lib/timeline/chat/renderers/deepresearch/ResearchAgentRenderer";
import { WebSearchToolRenderer } from "@/lib/timeline/chat/renderers/search/WebSearchToolRenderer";
import { InternalSearchToolRenderer } from "@/lib/timeline/chat/renderers/search/InternalSearchToolRenderer";

// Different types of chat packets using discriminated unions
interface GroupedPackets {
  packets: Packet[];
}

function isChatPacket(packet: Packet): packet is ChatPacket {
  return (
    packet.obj.type === PacketType.MESSAGE_START ||
    packet.obj.type === PacketType.MESSAGE_DELTA ||
    packet.obj.type === PacketType.MESSAGE_END
  );
}

function isWebSearchPacket(packet: Packet): boolean {
  if (packet.obj.type !== PacketType.SEARCH_TOOL_START) return false;
  return (packet.obj as SearchToolStart).is_internet_search === true;
}

function isInternalSearchPacket(packet: Packet): boolean {
  if (packet.obj.type !== PacketType.SEARCH_TOOL_START) return false;
  return (packet.obj as SearchToolStart).is_internet_search !== true;
}

function isImageToolPacket(packet: Packet) {
  return (
    packet.obj.type === PacketType.IMAGE_GENERATION_TOOL_START ||
    (packet.obj.type === PacketType.TOOL_CALL_ARGUMENT_DELTA &&
      (packet.obj as ToolCallArgumentDelta).tool_type ===
        IMAGE_GENERATION_TOOL_TYPE)
  );
}

function isPythonToolPacket(packet: Packet) {
  return (
    packet.obj.type === PacketType.PYTHON_TOOL_START ||
    (packet.obj.type === PacketType.TOOL_CALL_ARGUMENT_DELTA &&
      isCodeInterpreterToolType(
        (packet.obj as ToolCallArgumentDelta).tool_type
      ))
  );
}

function isCustomToolPacket(packet: Packet) {
  return packet.obj.type === PacketType.CUSTOM_TOOL_START;
}

function isFileReaderToolPacket(packet: Packet) {
  return packet.obj.type === PacketType.FILE_READER_START;
}

function isExecToolPacket(packet: Packet) {
  return (
    packet.obj.type === PacketType.EXEC_COMMAND_START ||
    packet.obj.type === PacketType.WRITE_STDIN_START
  );
}

function isApplyPatchToolPacket(packet: Packet) {
  return (
    packet.obj.type === PacketType.APPLY_PATCH_START ||
    packet.obj.type === PacketType.FILE_TOOL_PROGRESS
  );
}

function isPublishFilesToolPacket(packet: Packet) {
  return packet.obj.type === PacketType.PUBLISH_FILES_START;
}

function isFetchToolPacket(packet: Packet) {
  return packet.obj.type === PacketType.FETCH_TOOL_START;
}

function isMemoryToolPacket(packet: Packet) {
  return (
    packet.obj.type === PacketType.MEMORY_TOOL_START ||
    packet.obj.type === PacketType.MEMORY_TOOL_NO_ACCESS
  );
}

function isPostgresToolPacket(packet: Packet) {
  return packet.obj.type === PacketType.POSTGRES_TOOL_START;
}

function isReasoningPacket(packet: Packet): packet is ReasoningPacket {
  return (
    packet.obj.type === PacketType.REASONING_START ||
    packet.obj.type === PacketType.REASONING_DELTA ||
    packet.obj.type === PacketType.SECTION_END ||
    packet.obj.type === PacketType.ERROR
  );
}

function isDeepResearchPlanPacket(packet: Packet) {
  return (
    packet.obj.type === PacketType.DEEP_RESEARCH_PLAN_START ||
    packet.obj.type === PacketType.DEEP_RESEARCH_PLAN_DELTA
  );
}

function isResearchAgentPacket(packet: Packet) {
  // Check for any packet type that indicates a research agent group
  return (
    packet.obj.type === PacketType.RESEARCH_AGENT_START ||
    packet.obj.type === PacketType.INTERMEDIATE_REPORT_START ||
    packet.obj.type === PacketType.INTERMEDIATE_REPORT_DELTA ||
    packet.obj.type === PacketType.INTERMEDIATE_REPORT_CITED_DOCS
  );
}

export function findRenderer(
  groupedPackets: GroupedPackets
): MessageRenderer<any, any> | null {
  const { packets } = groupedPackets;

  if (packets.some(isChatPacket)) {
    return MessageTextRenderer;
  }
  // Deep research groups can also hold reasoning and fetch packets.
  if (packets.some(isDeepResearchPlanPacket)) {
    return DeepResearchPlanRenderer;
  }
  if (packets.some(isResearchAgentPacket)) {
    return ResearchAgentRenderer;
  }
  if (packets.some(isWebSearchPacket)) {
    return WebSearchToolRenderer;
  }
  if (packets.some(isInternalSearchPacket)) {
    return InternalSearchToolRenderer;
  }
  if (packets.some(isImageToolPacket)) {
    return ImageToolRenderer;
  }
  if (packets.some(isPythonToolPacket)) {
    return PythonToolRenderer;
  }
  if (packets.some(isFileReaderToolPacket)) {
    return FileReaderToolRenderer;
  }
  if (packets.some(isExecToolPacket)) {
    return ExecToolRenderer;
  }
  if (packets.some(isApplyPatchToolPacket)) {
    return ApplyPatchToolRenderer;
  }
  if (packets.some(isPublishFilesToolPacket)) {
    return PublishFilesToolRenderer;
  }
  // Spawns of one turn, which the timeline groups into one step
  if (packets.filter(isSpawnPacket).length > 1) {
    return AgentGroupRenderer;
  }
  if (packets.some(isAgentToolPacket)) {
    return AgentToolRenderer;
  }
  if (packets.some(isSkillToolPacket)) {
    return SkillToolRenderer;
  }
  if (packets.some(isBrowserToolPacket)) {
    return BrowserToolRenderer;
  }
  if (packets.some(isScheduleToolPacket)) {
    return ScheduledTaskToolRenderer;
  }
  if (packets.some(isCustomToolPacket)) {
    return CustomToolRenderer;
  }
  if (packets.some(isFetchToolPacket)) {
    return FetchToolRenderer;
  }
  if (packets.some(isMemoryToolPacket)) {
    return MemoryToolRenderer;
  }
  if (packets.some(isPostgresToolPacket)) {
    return PostgresToolRenderer;
  }
  if (packets.some(isCodeModePacket)) {
    return CodeModeRenderer;
  }
  // SECTION_END and ERROR match here, so this check must stay last.
  if (packets.some(isReasoningPacket)) {
    return ReasoningRenderer;
  }
  return null;
}

/** What a finished run did, by kind, for its one-line summary. */
export type RunStepKind =
  | "webSearch"
  | "search"
  | "query"
  | "chatHistory"
  | "read"
  | "browser"
  | "command"
  | "edit"
  | "publish"
  | "file"
  | "agent"
  | "skill"
  | "tool"
  | "image"
  | "memory";

// Built on first use: a renderer that draws nested steps imports this
// module, so not all renderers are defined while it loads.
let runStepKinds: Map<MessageRenderer<any, any>, RunStepKind> | null = null;

function getRunStepKinds(): Map<MessageRenderer<any, any>, RunStepKind> {
  runStepKinds ??= new Map<MessageRenderer<any, any>, RunStepKind>([
    [WebSearchToolRenderer, "webSearch"],
    [InternalSearchToolRenderer, "search"],
    [FetchToolRenderer, "read"],
    [BrowserToolRenderer, "browser"],
    [ExecToolRenderer, "command"],
    [PythonToolRenderer, "command"],
    // The knowledge-base query tool runs no command: its steps read
    // "Queried knowledge base", and the summary says the same. A query of
    // past chats is "chatHistory": see runStepKind.
    [PostgresToolRenderer, "query"],
    [ApplyPatchToolRenderer, "edit"],
    [PublishFilesToolRenderer, "publish"],
    [FileReaderToolRenderer, "file"],
    [AgentToolRenderer, "agent"],
    [AgentGroupRenderer, "agent"],
    [ResearchAgentRenderer, "agent"],
    [SkillToolRenderer, "skill"],
    [CustomToolRenderer, "tool"],
    [ImageToolRenderer, "image"],
    [MemoryToolRenderer, "memory"],
  ]);
  return runStepKinds;
}

/** The kind of a step, or null for one the summary leaves out: thinking, a
 *  research plan, a poll of a command that already runs, or a skill list. */
export function runStepKind(packets: Packet[]): RunStepKind | null {
  const renderer = findRenderer({ packets });
  if (!renderer) return null;
  if (
    renderer === ExecToolRenderer &&
    !packets.some(({ obj }) => obj.type === PacketType.EXEC_COMMAND_START)
  ) {
    return null;
  }
  if (renderer === SkillToolRenderer && isSkillListCall(packets)) return null;
  if (renderer === PostgresToolRenderer) {
    const start = packets.find(
      ({ obj }) => obj.type === PacketType.POSTGRES_TOOL_START
    )?.obj as PostgresToolStart | undefined;
    // Its step reads "Searched chat history", so the summary says that too.
    if (isChatHistoryQuery(start?.query ?? {})) return "chatHistory";
  }
  return getRunStepKinds().get(renderer) ?? null;
}

// Props interface for RendererComponent
interface RendererComponentProps {
  packets: Packet[];
  nestedCalls: NestedCall[];
  chatState: FullChatState;
  messageNodeId?: number;
  hasTimelineThinking?: boolean;
  onComplete: () => void;
  animate: boolean;
  restoredTextLength?: number;
  stopPacketSeen: boolean;
  stopReason?: StopReason;
  children: (result: RendererOutput) => JSX.Element;
}

// Custom comparison to prevent unnecessary re-renders
function areRendererPropsEqual(
  prev: RendererComponentProps,
  next: RendererComponentProps
): boolean {
  return (
    prev.packets === next.packets &&
    prev.nestedCalls === next.nestedCalls &&
    prev.stopPacketSeen === next.stopPacketSeen &&
    prev.stopReason === next.stopReason &&
    prev.animate === next.animate &&
    prev.restoredTextLength === next.restoredTextLength &&
    prev.chatState.agent?.id === next.chatState.agent?.id &&
    prev.messageNodeId === next.messageNodeId
    // Skip: onComplete, children (function refs), chatState (memoized upstream)
  );
}

// React component wrapper that directly uses renderer components
export const RendererComponent = memo(function RendererComponent({
  packets,
  nestedCalls,
  chatState,
  messageNodeId,
  hasTimelineThinking,
  onComplete,
  animate,
  restoredTextLength,
  stopPacketSeen,
  stopReason,
  children,
}: RendererComponentProps) {
  const RendererFn = findRenderer({ packets });

  if (!RendererFn) {
    return children([{ icon: null, status: null, content: <></> }]);
  }

  return (
    <RendererFn
      packets={packets}
      nestedCalls={nestedCalls}
      state={chatState}
      messageNodeId={messageNodeId}
      hasTimelineThinking={hasTimelineThinking}
      onComplete={onComplete}
      animate={animate}
      restoredTextLength={restoredTextLength}
      renderType={RenderType.FULL}
      stopPacketSeen={stopPacketSeen}
      stopReason={stopReason}
    >
      {(results: RendererOutput) => children(results)}
    </RendererFn>
  );
}, areRendererPropsEqual);
