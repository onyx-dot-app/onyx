import {
  PacketType,
  type MemoryToolObj,
  type MemoryToolPacket,
} from "@/app/app/services/streamingModels";
import {
  constructCurrentMemoryState,
  isMemoryWrite,
} from "@/lib/timeline/chat/renderers/memory/memoryStateUtils";

function packets(...objs: MemoryToolObj[]): MemoryToolPacket[] {
  return objs.map((obj) => ({
    placement: { turn_index: 0, tab_index: 0, sub_turn_index: null },
    obj,
  }));
}

describe("constructCurrentMemoryState", () => {
  it("counts a replace with the same text as no change", () => {
    const state = constructCurrentMemoryState(
      packets(
        { type: PacketType.MEMORY_TOOL_START, command: "str_replace" },
        {
          type: PacketType.MEMORY_TOOL_DELTA,
          command: "str_replace",
          path: "MEMORY.md",
          removed: "- a",
          added: "- a",
        },
        { type: PacketType.SECTION_END }
      )
    );
    expect(state.change).toBeNull();
  });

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
          removed: "- Uses npm",
          added: "- Uses pnpm",
        },
        { type: PacketType.SECTION_END }
      )
    );
    expect(state.path).toBe("projects/onyx.md");
    expect(state.change?.added).toBe("- Uses pnpm");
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

  it.each(["view", "search_chats"] as const)(
    "does not count %s as a write",
    (command) => {
      expect(
        isMemoryWrite({
          command,
          path: null,
          removed: null,
          added: null,
          query: null,
        })
      ).toBe(false);
    }
  );
});
