import {
  PacketType,
  MemoryToolPacket,
  MemoryToolDelta,
} from "@/app/app/services/streamingModels";
import { hasToolError } from "@/lib/timeline/chat/message/messageComponents/toolDisplayHelpers";

export interface MemoryState {
  hasStarted: boolean;
  noAccess: boolean;
  memoryText: string | null;
  operation: "add" | "update" | null;
  memoryId: number | null;
  index: number | null;
  failed: boolean;
}

/** Constructs the current memory state from memory tool packets. */
export function constructCurrentMemoryState(
  packets: MemoryToolPacket[]
): MemoryState {
  const startPacket = packets.find(
    (packet) => packet.obj.type === PacketType.MEMORY_TOOL_START
  );
  const noAccessPacket = packets.find(
    (packet) => packet.obj.type === PacketType.MEMORY_TOOL_NO_ACCESS
  );
  const deltaPacket = packets.find(
    (packet) => packet.obj.type === PacketType.MEMORY_TOOL_DELTA
  )?.obj as MemoryToolDelta | undefined;
  const hasStarted = Boolean(startPacket || noAccessPacket);
  const noAccess = Boolean(noAccessPacket);
  const memoryText = deltaPacket?.memory_text ?? null;
  const operation = deltaPacket?.operation ?? null;
  const memoryId = deltaPacket?.memory_id ?? null;
  const index = deltaPacket?.index ?? null;
  const failed = hasToolError(packets);

  return {
    hasStarted,
    noAccess,
    memoryText,
    operation,
    memoryId,
    index,
    failed,
  };
}
