import {
  CODE_INTERPRETER_TOOL_TYPES,
  Packet,
  PacketType,
  ToolCallArgumentDelta,
} from "@/chat/streamingModels";
import {
  isDeepResearchPlanPackets,
  isMemoryToolPackets,
} from "@/chat/timeline/packetHelpers";

import { MessageTextRenderer } from "./MessageTextRenderer";
import { ReasoningRenderer } from "./ReasoningRenderer";
import type { DispatchRenderer } from "./timelineContract";

function isChatPacket(packet: Packet): boolean {
  return (
    packet.obj.type === PacketType.MESSAGE_START ||
    packet.obj.type === PacketType.MESSAGE_DELTA ||
    packet.obj.type === PacketType.MESSAGE_END
  );
}

function isResearchAgentPacket(packet: Packet): boolean {
  return (
    packet.obj.type === PacketType.RESEARCH_AGENT_START ||
    packet.obj.type === PacketType.INTERMEDIATE_REPORT_START ||
    packet.obj.type === PacketType.INTERMEDIATE_REPORT_DELTA ||
    packet.obj.type === PacketType.INTERMEDIATE_REPORT_CITED_DOCS
  );
}

function isSearchToolPacket(packet: Packet): boolean {
  return packet.obj.type === PacketType.SEARCH_TOOL_START;
}

function isImageToolPacket(packet: Packet): boolean {
  return packet.obj.type === PacketType.IMAGE_GENERATION_TOOL_START;
}

function isPythonToolPacket(packet: Packet): boolean {
  return (
    packet.obj.type === PacketType.PYTHON_TOOL_START ||
    (packet.obj.type === PacketType.TOOL_CALL_ARGUMENT_DELTA &&
      (packet.obj as ToolCallArgumentDelta).tool_type ===
        CODE_INTERPRETER_TOOL_TYPES.PYTHON)
  );
}

function isFileReaderToolPacket(packet: Packet): boolean {
  return packet.obj.type === PacketType.FILE_READER_START;
}

function isCustomToolPacket(packet: Packet): boolean {
  return packet.obj.type === PacketType.CUSTOM_TOOL_START;
}

function isFetchToolPacket(packet: Packet): boolean {
  return packet.obj.type === PacketType.FETCH_TOOL_START;
}

function isReasoningPacket(packet: Packet): boolean {
  return (
    packet.obj.type === PacketType.REASONING_START ||
    packet.obj.type === PacketType.REASONING_DELTA ||
    packet.obj.type === PacketType.SECTION_END ||
    packet.obj.type === PacketType.ERROR
  );
}

export function findRenderer(packets: Packet[]): DispatchRenderer | null {
  if (packets.some(isChatPacket)) {
    return MessageTextRenderer;
  }

  if (isDeepResearchPlanPackets(packets)) {
    return null;
  }
  if (packets.some(isResearchAgentPacket)) {
    return null;
  }

  if (packets.some(isSearchToolPacket)) {
    return null;
  }
  if (packets.some(isImageToolPacket)) {
    return null;
  }
  if (packets.some(isPythonToolPacket)) {
    return null;
  }
  if (packets.some(isFileReaderToolPacket)) {
    return null;
  }
  if (packets.some(isCustomToolPacket)) {
    return null;
  }
  if (packets.some(isFetchToolPacket)) {
    return null;
  }
  if (isMemoryToolPackets(packets)) {
    return null;
  }

  if (packets.some(isReasoningPacket)) {
    return ReasoningRenderer;
  }

  return null;
}
