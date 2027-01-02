import React, { JSX, memo } from "react";
import {
  ChatPacket,
  isCodeInterpreterToolType,
  IMAGE_GENERATION_TOOL_TYPE,
  MemoryToolPacket,
  Packet,
  PacketType,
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
import {
  HostPageToolRenderer,
  isHostPageToolPacket,
} from "@/lib/timeline/chat/renderers/sandbox/HostPageToolRenderer";
import { PublishFilesToolRenderer } from "@/lib/timeline/chat/renderers/sandbox/PublishFilesToolRenderer";
import {
  BrowserToolRenderer,
  isBrowserToolPacket,
} from "@/lib/timeline/chat/renderers/sandbox/BrowserToolRenderer";
import {
  ConnectorToolRenderer,
  IntegrationConnectedRenderer,
  isConnectorToolPacket,
  isIntegrationConnectedPacket,
} from "@/lib/timeline/chat/renderers/connectors/ConnectorToolRenderer";
import {
  isScheduleToolPacket,
  ScheduledTaskToolRenderer,
} from "@/lib/timeline/chat/renderers/scheduledTasks/ScheduledTaskToolRenderer";
import { FileReaderToolRenderer } from "@/lib/timeline/chat/renderers/filereader/FileReaderToolRenderer";
import { FetchToolRenderer } from "@/lib/timeline/chat/renderers/fetch/FetchToolRenderer";
import { MemoryToolRenderer } from "@/lib/timeline/chat/renderers/memory/MemoryToolRenderer";
import {
  constructCurrentMemoryState,
  isMemoryRead,
  isMemoryWrite,
  PAST_CHAT_COMMANDS,
} from "@/lib/timeline/chat/renderers/memory/memoryStateUtils";
import { PostgresToolRenderer } from "@/lib/timeline/chat/renderers/postgres/PostgresToolRenderer";
import { DeepResearchPlanRenderer } from "@/lib/timeline/chat/renderers/deepresearch/DeepResearchPlanRenderer";
import { ResearchAgentRenderer } from "@/lib/timeline/chat/renderers/deepresearch/ResearchAgentRenderer";
import { WebSearchToolRenderer } from "@/lib/timeline/chat/renderers/search/WebSearchToolRenderer";
import { InternalSearchToolRenderer } from "@/lib/timeline/chat/renderers/search/InternalSearchToolRenderer";
import {
  isQuestionPacket,
  QuestionToolRenderer,
} from "@/lib/timeline/chat/renderers/question/QuestionToolRenderer";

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
  if (packets.filter(isSpawnPacket).length > 1) {
    return AgentGroupRenderer;
  }
  if (packets.some(isAgentToolPacket)) {
    return AgentToolRenderer;
  }
  if (packets.some(isSkillToolPacket)) {
    return SkillToolRenderer;
  }
  if (packets.some(isHostPageToolPacket)) {
    return HostPageToolRenderer;
  }
  if (packets.some(isBrowserToolPacket)) {
    return BrowserToolRenderer;
  }
  if (packets.some(isScheduleToolPacket)) {
    return ScheduledTaskToolRenderer;
  }
  if (packets.some(isConnectorToolPacket)) {
    return ConnectorToolRenderer;
  }
  if (packets.some(isIntegrationConnectedPacket)) {
    return IntegrationConnectedRenderer;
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
    return null;
  }
  // A tool that asks the user from its own call keeps its renderer; this is
  // the agent's own question call.
  if (packets.some(isQuestionPacket)) {
    return QuestionToolRenderer;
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
  | "memory"
  | "memoryRead"
  | "pastChats";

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
    // A run of only knowledge-base queries is summarized by the tool's name;
    // among other kinds the summary counts them as commands (AgentTimeline).
    [PostgresToolRenderer, "query"],
    [ApplyPatchToolRenderer, "edit"],
    [PublishFilesToolRenderer, "publish"],
    // Hosting a page is the last part of publishing it.
    [HostPageToolRenderer, "publish"],
    [FileReaderToolRenderer, "file"],
    [AgentToolRenderer, "agent"],
    [AgentGroupRenderer, "agent"],
    [ResearchAgentRenderer, "agent"],
    [SkillToolRenderer, "skill"],
    [CustomToolRenderer, "tool"],
    [ConnectorToolRenderer, "tool"],
    [ImageToolRenderer, "image"],
    [MemoryToolRenderer, "memory"],
  ]);
  return runStepKinds;
}

/** The kind of a step, or null for one the summary leaves out: thinking, a
 *  research plan, a poll of a command that already runs, or a skill list. A
 *  memory step that reads past chats is a past-chat step. */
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
  if (renderer === MemoryToolRenderer) {
    const state = constructCurrentMemoryState(packets as MemoryToolPacket[]);
    if (state.command !== null && PAST_CHAT_COMMANDS.has(state.command)) {
      return "pastChats";
    }
    // A finished call says whether it changed memory; a running one, or one
    // saved before calls reported it, counts by its command.
    const changed = state.change
      ? isMemoryWrite(state.change)
      : !isMemoryRead(state.command);
    return changed ? "memory" : "memoryRead";
  }
  return getRunStepKinds().get(renderer) ?? null;
}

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
