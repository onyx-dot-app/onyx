import {
  PacketType,
  MemoryCommand,
  MemoryToolPacket,
  MemoryToolDelta,
  MemoryToolStart,
} from "@/app/app/services/streamingModels";

/** One finished memory call. */
export interface MemoryChange {
  command: MemoryCommand;
  path: string | null;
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

/** A command that reads memory files; saved chats can hold "view". */
export const isMemoryRead = (command: MemoryCommand | null): boolean =>
  command === "list" || command === "read" || command === "view";

/** A change that saved memory; a `bio` call that changed nothing has no path. */
export const isMemoryWrite = (change: MemoryChange): boolean =>
  !isMemoryRead(change.command) &&
  change.command !== "search_chats" &&
  !(change.command === "remember" && change.path === null);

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
    change: delta
      ? { command: delta.command, path: delta.path, query: delta.query ?? null }
      : null,
    isComplete,
  };
}
