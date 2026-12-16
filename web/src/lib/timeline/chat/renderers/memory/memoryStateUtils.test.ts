import {
  PacketType,
  type MemoryToolObj,
  type MemoryToolPacket,
} from "@/app/app/services/streamingModels";
import {
  constructCurrentMemoryState,
  isMemoryRead,
  isMemoryWrite,
} from "@/lib/timeline/chat/renderers/memory/memoryStateUtils";

function packets(...objs: MemoryToolObj[]): MemoryToolPacket[] {
  return objs.map((obj) => ({
    placement: { turn_index: 0, tab_index: 0, sub_turn_index: null },
    obj,
  }));
}

describe("constructCurrentMemoryState", () => {
  it("reads the command and path from the start before the result", () => {
    const state = constructCurrentMemoryState(
      packets({
        type: PacketType.MEMORY_TOOL_START,
        command: "append",
        path: "MEMORY.md",
      })
    );
    expect(state).toMatchObject({
      hasStarted: true,
      command: "append",
      path: "MEMORY.md",
      change: null,
      isComplete: false,
    });
  });

  it("takes the saved change from the delta", () => {
    const state = constructCurrentMemoryState(
      packets(
        { type: PacketType.MEMORY_TOOL_START, command: "str_replace" },
        {
          type: PacketType.MEMORY_TOOL_DELTA,
          command: "str_replace",
          path: "projects/onyx.md",
        },
        { type: PacketType.SECTION_END }
      )
    );
    expect(state.path).toBe("projects/onyx.md");
    expect(state.change?.path).toBe("projects/onyx.md");
    expect(state.isComplete).toBe(true);
    expect(state.change && isMemoryWrite(state.change)).toBe(true);
  });

  it("has no change when the call ends without a delta", () => {
    const state = constructCurrentMemoryState(
      packets(
        { type: PacketType.MEMORY_TOOL_START, command: "view", path: "a.md" },
        { type: PacketType.SECTION_END }
      )
    );
    expect(state.isComplete).toBe(true);
    expect(state.change).toBeNull();
  });

  it.each(["list", "read", "write", "append", "delete", "remember"] as const)(
    "counts %s as a read only when it reads",
    (command) => {
      const reads = command === "list" || command === "read";
      expect(isMemoryRead(command)).toBe(reads);
      expect(isMemoryWrite({ command, path: "a.md", query: null })).toBe(
        !reads
      );
    }
  );

  it("does not count a bio call that changed nothing as a write", () => {
    expect(
      isMemoryWrite({ command: "remember", path: null, query: null })
    ).toBe(false);
    expect(
      isMemoryWrite({ command: "remember", path: "MEMORY.md", query: null })
    ).toBe(true);
  });

  it.each(["view", "search_chats"] as const)(
    "does not count %s as a write",
    (command) => {
      expect(isMemoryWrite({ command, path: null, query: null })).toBe(false);
    }
  );
});
