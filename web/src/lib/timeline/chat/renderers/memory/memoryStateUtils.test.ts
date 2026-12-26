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

  it.each([true, false])(
    "counts a call as a write exactly when it reports changed=%s",
    (changed) => {
      expect(
        isMemoryWrite({
          command: "remember",
          path: "MEMORY.md",
          query: null,
          changed,
        })
      ).toBe(changed);
    }
  );

  it("takes the reported change from the delta", () => {
    const state = constructCurrentMemoryState(
      packets(
        { type: PacketType.MEMORY_TOOL_START, command: "remember" },
        {
          type: PacketType.MEMORY_TOOL_DELTA,
          command: "remember",
          path: null,
          changed: false,
        },
        { type: PacketType.SECTION_END }
      )
    );
    expect(state.change && isMemoryWrite(state.change)).toBe(false);
  });

  // Calls saved before the backend reported a change count by their command.
  it.each(["list", "read", "write", "append", "delete", "remember"] as const)(
    "counts an unreported %s as a read only when it reads",
    (command) => {
      const reads = command === "list" || command === "read";
      expect(isMemoryRead(command)).toBe(reads);
      expect(
        isMemoryWrite({ command, path: "a.md", query: null, changed: null })
      ).toBe(!reads);
    }
  );

  it.each([
    "view",
    "search_chats",
    "search_past_chats",
    "search_personal_context",
    "recent_chats",
    "read_chat",
  ] as const)("does not count an unreported %s as a write", (command) => {
    expect(
      isMemoryWrite({ command, path: null, query: null, changed: null })
    ).toBe(false);
  });
});
