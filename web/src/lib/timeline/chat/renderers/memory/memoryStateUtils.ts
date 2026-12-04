import {
  PacketType,
  MemoryCommand,
  MemoryToolPacket,
  MemoryToolDelta,
  MemoryToolStart,
} from "@/app/app/services/streamingModels";

/** One saved change to a memory file. */
export interface MemoryChange {
  command: MemoryCommand;
  path: string | null;
  removed: string | null;
  added: string | null;
  query: string | null;
}

export interface MemoryState {
  hasStarted: boolean;
  noAccess: boolean;
  command: MemoryCommand | null;
  path: string | null;
  query: string | null;
  /** Set once the call succeeds. */
  change: MemoryChange | null;
  isComplete: boolean;
}

export const isMemoryWrite = (change: MemoryChange): boolean =>
  change.command !== "view" && change.command !== "search_chats";

/** Constructs the current memory state from memory tool packets. */
export function constructCurrentMemoryState(
  packets: MemoryToolPacket[]
): MemoryState {
  const objs = packets.map((packet) => packet.obj);
  const start = objs.find(
    (obj): obj is MemoryToolStart => obj.type === PacketType.MEMORY_TOOL_START
  );
  const noAccess = objs.some(
    (obj) => obj.type === PacketType.MEMORY_TOOL_NO_ACCESS
  );
  const delta = objs.find(
    (obj): obj is MemoryToolDelta => obj.type === PacketType.MEMORY_TOOL_DELTA
  );
  const isComplete = objs.some(
    (obj) =>
      obj.type === PacketType.SECTION_END || obj.type === PacketType.ERROR
  );

  return {
    hasStarted: Boolean(start || noAccess),
    noAccess,
    command: delta?.command ?? start?.command ?? null,
    path: delta?.path ?? start?.path ?? null,
    query: delta?.query ?? start?.query ?? null,
    // A replace with the same text saved nothing.
    change:
      delta &&
      !(delta.command === "str_replace" && delta.removed === delta.added)
        ? {
            command: delta.command,
            path: delta.path,
            removed: delta.removed,
            added: delta.added,
            query: delta.query ?? null,
          }
        : null,
    isComplete,
  };
}
