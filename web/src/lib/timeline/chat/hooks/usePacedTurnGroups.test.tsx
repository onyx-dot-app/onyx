/**
 * Tests for usePacedTurnGroups hook
 *
 * Tests the pacing logic that reveals steps with delays during streaming.
 * Uses @testing-library/react's renderHook with fake timers.
 */
import { renderHook, act } from "@testing-library/react";
import { PacketType, Packet } from "@/app/app/services/streamingModels";
import { TurnGroup, TransformedStep } from "../transformers";
import { GroupedPacket } from "./packetProcessor";
import { usePacedTurnGroups } from "./usePacedTurnGroups";

/**
 * Create a mock TransformedStep with a TOOL_START packet
 */
function createStep(
  turnIndex: number,
  tabIndex: number,
  packetType: PacketType = PacketType.SEARCH_TOOL_START
): TransformedStep {
  const packets = [
    {
      placement: { turn_index: turnIndex, tab_index: tabIndex },
      obj: { type: packetType },
    } as Packet,
  ];
  const key = `${turnIndex}-${tabIndex}`;
  return {
    key,
    groupKey: key,
    turnIndex,
    tabIndex,
    packets,
    nestedCalls: [],
    streamPackets: packets,
    codeMode: null,
  };
}

/**
 * Create a TurnGroup from steps
 */
function createTurnGroup(steps: TransformedStep[]): TurnGroup {
  if (steps.length === 0) throw new Error("TurnGroup needs at least one step");
  return {
    turnIndex: steps[0]!.turnIndex,
    steps,
  };
}

/**
 * Create a mock display group (MESSAGE_START)
 */
function createDisplayGroup(turnIndex: number): GroupedPacket {
  const packets = [
    {
      placement: { turn_index: turnIndex, tab_index: 0 },
      obj: {
        type: PacketType.MESSAGE_START,
        id: "msg-1",
        content: "",
        final_documents: null,
      },
    } as Packet,
  ];
  return {
    turn_index: turnIndex,
    tab_index: 0,
    packets,
    nestedCalls: [],
    streamPackets: packets,
    codeMode: null,
  };
}

describe("usePacedTurnGroups", () => {
  beforeEach(() => {
    jest.useFakeTimers();
  });

  afterEach(() => {
    jest.useRealTimers();
  });

  describe("initial state", () => {
    test("returns empty arrays when no turn groups provided", () => {
      const { result } = renderHook(() =>
        usePacedTurnGroups([], [], false, 1, false)
      );

      expect(result.current.pacedTurnGroups).toEqual([]);
      expect(result.current.pacedDisplayGroups).toEqual([]);
      expect(result.current.pacedFinalAnswerComing).toBe(false);
    });
  });

  describe("bypass pacing for completed messages", () => {
    test("returns all turn groups immediately when stopPacketSeen on first render", () => {
      const step1 = createStep(0, 0);
      const step2 = createStep(1, 0);
      const turnGroups = [createTurnGroup([step1]), createTurnGroup([step2])];
      const displayGroups = [createDisplayGroup(2)];

      const { result } = renderHook(() =>
        usePacedTurnGroups(turnGroups, displayGroups, true, 1, true)
      );

      expect(result.current.pacedTurnGroups.length).toBe(2);
      expect(result.current.pacedDisplayGroups.length).toBe(1);
      expect(result.current.pacedFinalAnswerComing).toBe(true);
    });
  });

  describe("stop packet handling", () => {
    test("flushes all pending steps when stop packet received", () => {
      const step1 = createStep(0, 0);
      const step2 = createStep(1, 0);
      const step3 = createStep(2, 0);

      // Start with first step
      const { result, rerender } = renderHook(
        ({ turnGroups, stopPacketSeen }) =>
          usePacedTurnGroups(turnGroups, [], stopPacketSeen, 1, false),
        {
          initialProps: {
            turnGroups: [createTurnGroup([step1])],
            stopPacketSeen: false,
          },
        }
      );

      // First step revealed immediately
      expect(result.current.pacedTurnGroups.length).toBe(1);

      rerender({
        turnGroups: [
          createTurnGroup([step1]),
          createTurnGroup([step2]),
          createTurnGroup([step3]),
        ],
        stopPacketSeen: false,
      });

      // Still only first step (others pending)
      expect(result.current.pacedTurnGroups.length).toBe(1);

      rerender({
        turnGroups: [
          createTurnGroup([step1]),
          createTurnGroup([step2]),
          createTurnGroup([step3]),
        ],
        stopPacketSeen: true,
      });

      expect(result.current.pacedTurnGroups.length).toBe(3);
    });
  });

  describe("nodeId change reset", () => {
    test("resets pacing state when nodeId changes", () => {
      const step1 = createStep(0, 0);
      const turnGroups = [createTurnGroup([step1])];

      const { result, rerender } = renderHook(
        ({ nodeId }) =>
          usePacedTurnGroups(turnGroups, [], false, nodeId, false),
        { initialProps: { nodeId: 1 } }
      );

      expect(result.current.pacedTurnGroups.length).toBe(1);

      rerender({ nodeId: 2 });

      // First step of new message revealed immediately
      expect(result.current.pacedTurnGroups.length).toBe(1);
    });
  });

  describe("step pacing", () => {
    test("first step is revealed immediately", () => {
      const step1 = createStep(0, 0);
      const turnGroups = [createTurnGroup([step1])];

      const { result } = renderHook(() =>
        usePacedTurnGroups(turnGroups, [], false, 1, false)
      );

      // First step revealed immediately without timer
      expect(result.current.pacedTurnGroups.length).toBe(1);
      expect(result.current.pacedTurnGroups[0]?.steps[0]?.key).toBe("0-0");
    });

    test("second step is revealed after 200ms delay", () => {
      const step1 = createStep(0, 0);

      const { result, rerender } = renderHook(
        ({ turnGroups }) => usePacedTurnGroups(turnGroups, [], false, 1, false),
        { initialProps: { turnGroups: [createTurnGroup([step1])] } }
      );

      // First step revealed
      expect(result.current.pacedTurnGroups.length).toBe(1);

      const step2 = createStep(1, 0);
      rerender({
        turnGroups: [createTurnGroup([step1]), createTurnGroup([step2])],
      });

      // Still only first step
      expect(result.current.pacedTurnGroups.length).toBe(1);

      act(() => {
        jest.advanceTimersByTime(200);
      });

      expect(result.current.pacedTurnGroups.length).toBe(2);
    });

    test("third step is revealed after 400ms total (200ms after second)", () => {
      const step1 = createStep(0, 0);

      const { result, rerender } = renderHook(
        ({ turnGroups }) => usePacedTurnGroups(turnGroups, [], false, 1, false),
        { initialProps: { turnGroups: [createTurnGroup([step1])] } }
      );

      // First step revealed
      expect(result.current.pacedTurnGroups.length).toBe(1);

      const step2 = createStep(1, 0);
      const step3 = createStep(2, 0);
      rerender({
        turnGroups: [
          createTurnGroup([step1]),
          createTurnGroup([step2]),
          createTurnGroup([step3]),
        ],
      });

      // Still only first step
      expect(result.current.pacedTurnGroups.length).toBe(1);

      // After 200ms - second step
      act(() => {
        jest.advanceTimersByTime(200);
      });
      expect(result.current.pacedTurnGroups.length).toBe(2);

      // After another 200ms (400ms total) - third step
      act(() => {
        jest.advanceTimersByTime(200);
      });
      expect(result.current.pacedTurnGroups.length).toBe(3);
    });

    test("same-type steps are paced with delay (NOT batched)", () => {
      const step1 = createStep(0, 0, PacketType.SEARCH_TOOL_START);

      const { result, rerender } = renderHook(
        ({ turnGroups }) => usePacedTurnGroups(turnGroups, [], false, 1, false),
        { initialProps: { turnGroups: [createTurnGroup([step1])] } }
      );

      // First step revealed immediately
      expect(result.current.pacedTurnGroups.length).toBe(1);

      // Add two more SEARCH_TOOL steps (same type as first)
      const step2 = createStep(1, 0, PacketType.SEARCH_TOOL_START);
      const step3 = createStep(2, 0, PacketType.SEARCH_TOOL_START);
      rerender({
        turnGroups: [
          createTurnGroup([step1]),
          createTurnGroup([step2]),
          createTurnGroup([step3]),
        ],
      });

      // Still only first step - same-type steps should NOT be batched
      expect(result.current.pacedTurnGroups.length).toBe(1);

      // After 200ms - second step (even though same type)
      act(() => {
        jest.advanceTimersByTime(200);
      });
      expect(result.current.pacedTurnGroups.length).toBe(2);

      // After another 200ms - third step (even though same type)
      act(() => {
        jest.advanceTimersByTime(200);
      });
      expect(result.current.pacedTurnGroups.length).toBe(3);
    });

    test("different-type steps are paced with delay", () => {
      const step1 = createStep(0, 0, PacketType.SEARCH_TOOL_START);

      const { result, rerender } = renderHook(
        ({ turnGroups }) => usePacedTurnGroups(turnGroups, [], false, 1, false),
        { initialProps: { turnGroups: [createTurnGroup([step1])] } }
      );

      // First step revealed immediately
      expect(result.current.pacedTurnGroups.length).toBe(1);

      const step2 = createStep(1, 0, PacketType.PYTHON_TOOL_START);
      rerender({
        turnGroups: [createTurnGroup([step1]), createTurnGroup([step2])],
      });

      // Still only first step
      expect(result.current.pacedTurnGroups.length).toBe(1);

      // After 200ms - second step
      act(() => {
        jest.advanceTimersByTime(200);
      });
      expect(result.current.pacedTurnGroups.length).toBe(2);
    });
  });

  describe("display groups", () => {
    test("display groups shown only after tool pacing complete", () => {
      const step1 = createStep(0, 0);
      const displayGroup = createDisplayGroup(1);

      const { result, rerender } = renderHook(
        ({ turnGroups }) =>
          usePacedTurnGroups(turnGroups, [displayGroup], false, 1, true),
        { initialProps: { turnGroups: [createTurnGroup([step1])] } }
      );

      // First step revealed, but display groups hidden until pacing complete
      expect(result.current.pacedTurnGroups.length).toBe(1);

      const step2 = createStep(1, 0);
      rerender({
        turnGroups: [createTurnGroup([step1]), createTurnGroup([step2])],
      });

      expect(result.current.pacedDisplayGroups.length).toBe(0);

      act(() => {
        jest.advanceTimersByTime(200);
      });

      expect(result.current.pacedTurnGroups.length).toBe(2);
      expect(result.current.pacedDisplayGroups.length).toBe(1);
    });

    test("display groups shown immediately when no tool steps", () => {
      const displayGroup = createDisplayGroup(0);

      const { result } = renderHook(() =>
        usePacedTurnGroups([], [displayGroup], false, 1, true)
      );

      expect(result.current.pacedDisplayGroups.length).toBe(1);
      expect(result.current.pacedFinalAnswerComing).toBe(true);
    });
  });

  describe("pacedFinalAnswerComing", () => {
    test("returns false when tool pacing not complete", () => {
      const step1 = createStep(0, 0);

      const { result, rerender } = renderHook(
        ({ turnGroups }) => usePacedTurnGroups(turnGroups, [], false, 1, true),
        { initialProps: { turnGroups: [createTurnGroup([step1])] } }
      );

      const step2 = createStep(1, 0);
      rerender({
        turnGroups: [createTurnGroup([step1]), createTurnGroup([step2])],
      });

      expect(result.current.pacedFinalAnswerComing).toBe(false);

      act(() => {
        jest.advanceTimersByTime(200);
      });

      expect(result.current.pacedFinalAnswerComing).toBe(true);
    });

    test("returns true when bypassing pacing", () => {
      const step1 = createStep(0, 0);
      const turnGroups = [createTurnGroup([step1])];

      const { result } = renderHook(() =>
        usePacedTurnGroups(turnGroups, [], true, 1, true)
      );

      // Bypassing pacing, so finalAnswerComing passed through
      expect(result.current.pacedFinalAnswerComing).toBe(true);
    });
  });

  describe("tool-after-message transition", () => {
    test("resets toolPacingComplete when finalAnswerComing goes true → false with new tool step", () => {
      const displayGroup = createDisplayGroup(0);

      const { result, rerender } = renderHook(
        ({ turnGroups, finalAnswerComing }) =>
          usePacedTurnGroups(
            turnGroups,
            [displayGroup],
            false,
            1,
            finalAnswerComing
          ),
        {
          initialProps: {
            turnGroups: [] as TurnGroup[],
            finalAnswerComing: true,
          },
        }
      );

      expect(result.current.pacedDisplayGroups.length).toBe(1);
      expect(result.current.pacedFinalAnswerComing).toBe(true);

      const step1 = createStep(0, 0);
      rerender({
        turnGroups: [createTurnGroup([step1])],
        finalAnswerComing: false,
      });

      // toolPacingComplete was reset, so display groups should be hidden
      // (first tool step is revealed immediately, but pacing just re-started)
      expect(result.current.pacedTurnGroups.length).toBe(1);
      expect(result.current.pacedDisplayGroups.length).toBe(0);

      // Step 3: Add a second tool step so pacing is not yet complete
      const step2 = createStep(1, 0);
      rerender({
        turnGroups: [createTurnGroup([step1]), createTurnGroup([step2])],
        finalAnswerComing: false,
      });

      expect(result.current.pacedDisplayGroups.length).toBe(0);

      act(() => {
        jest.advanceTimersByTime(200);
      });

      expect(result.current.pacedTurnGroups.length).toBe(2);
      expect(result.current.pacedDisplayGroups.length).toBe(1);
    });
  });

  describe("referential stability", () => {
    test("returns same array reference when turn groups have not changed", () => {
      const step1 = createStep(0, 0);

      const { result, rerender } = renderHook(
        ({ turnGroups }) => usePacedTurnGroups(turnGroups, [], false, 1, false),
        { initialProps: { turnGroups: [createTurnGroup([step1])] } }
      );

      // First step revealed immediately
      expect(result.current.pacedTurnGroups.length).toBe(1);

      const step2 = createStep(1, 0);
      rerender({
        turnGroups: [createTurnGroup([step1]), createTurnGroup([step2])],
      });
      act(() => {
        jest.advanceTimersByTime(200);
      });
      expect(result.current.pacedTurnGroups.length).toBe(2);

      const stableRef = result.current.pacedTurnGroups;

      rerender({
        turnGroups: [createTurnGroup([step1]), createTurnGroup([step2])],
      });

      expect(result.current.pacedTurnGroups).toBe(stableRef);
    });

    test("preserves completed group references when streaming group changes", () => {
      const step1 = createStep(0, 0);

      const { result, rerender } = renderHook(
        ({ turnGroups, stopPacketSeen }) =>
          usePacedTurnGroups(turnGroups, [], stopPacketSeen, 1, false),
        {
          initialProps: {
            turnGroups: [createTurnGroup([step1])],
            stopPacketSeen: false,
          },
        }
      );

      // First step revealed immediately
      expect(result.current.pacedTurnGroups.length).toBe(1);

      const step2 = createStep(1, 0);
      rerender({
        turnGroups: [createTurnGroup([step1]), createTurnGroup([step2])],
        stopPacketSeen: false,
      });
      act(() => {
        jest.advanceTimersByTime(200);
      });
      expect(result.current.pacedTurnGroups.length).toBe(2);

      const firstGroupRef = result.current.pacedTurnGroups[0];

      const packets = [
        ...step2.packets,
        {
          placement: { turn_index: 1, tab_index: 0 },
          obj: { type: PacketType.SEARCH_TOOL_START },
        } as Packet,
      ];
      const step2Updated: TransformedStep = {
        ...step2,
        packets,
        streamPackets: packets,
      };
      rerender({
        turnGroups: [createTurnGroup([step1]), createTurnGroup([step2Updated])],
        stopPacketSeen: false,
      });

      // First group (completed) should keep the same object reference
      expect(result.current.pacedTurnGroups[0]).toBe(firstGroupRef);
      expect(result.current.pacedTurnGroups.length).toBe(2);
      expect(result.current.pacedTurnGroups[1]!.steps[0]).toBe(step2Updated);
    });

    test("returns the updated step when only a nested call changes", () => {
      const step = createStep(0, 0, PacketType.RESEARCH_AGENT_START);

      const { result, rerender } = renderHook(
        ({ turnGroups }) => usePacedTurnGroups(turnGroups, [], false, 1, false),
        { initialProps: { turnGroups: [createTurnGroup([step])] } }
      );
      expect(result.current.pacedTurnGroups[0]!.steps[0]).toBe(step);

      const nestedPacket = {
        placement: { turn_index: 0, tab_index: 0, sub_turn_index: 0 },
        obj: { type: PacketType.SEARCH_TOOL_START },
      } as Packet;
      const stepWithNestedCall: TransformedStep = {
        ...step,
        nestedCalls: [
          { subTurnIndex: 0, packets: [nestedPacket], complete: false },
        ],
        streamPackets: [...step.streamPackets, nestedPacket],
      };
      rerender({ turnGroups: [createTurnGroup([stepWithNestedCall])] });

      expect(result.current.pacedTurnGroups[0]!.steps[0]).toBe(
        stepWithNestedCall
      );
    });

    test("returns new array reference when a new step is revealed", () => {
      const step1 = createStep(0, 0);

      const { result, rerender } = renderHook(
        ({ turnGroups }) => usePacedTurnGroups(turnGroups, [], false, 1, false),
        { initialProps: { turnGroups: [createTurnGroup([step1])] } }
      );

      const firstResult = result.current.pacedTurnGroups;
      expect(firstResult.length).toBe(1);

      const step2 = createStep(1, 0);
      rerender({
        turnGroups: [createTurnGroup([step1]), createTurnGroup([step2])],
      });
      act(() => {
        jest.advanceTimersByTime(200);
      });

      // Array reference must differ (length changed)
      expect(result.current.pacedTurnGroups).not.toBe(firstResult);
      expect(result.current.pacedTurnGroups.length).toBe(2);
    });
  });

  describe("timer cleanup", () => {
    test("clears timer on unmount", () => {
      const step1 = createStep(0, 0);

      const { result, rerender, unmount } = renderHook(
        ({ turnGroups }) => usePacedTurnGroups(turnGroups, [], false, 1, false),
        { initialProps: { turnGroups: [createTurnGroup([step1])] } }
      );

      const step2 = createStep(1, 0);
      rerender({
        turnGroups: [createTurnGroup([step1]), createTurnGroup([step2])],
      });

      // Unmount before timer fires
      unmount();

      act(() => {
        jest.advanceTimersByTime(200);
      });

      // No assertion needed - just verifying no errors on timer fire after unmount
    });

    test("clears timer on nodeId change", () => {
      const step1 = createStep(0, 0);

      const { result, rerender } = renderHook(
        ({ turnGroups, nodeId }) =>
          usePacedTurnGroups(turnGroups, [], false, nodeId, false),
        {
          initialProps: {
            turnGroups: [createTurnGroup([step1])],
            nodeId: 1,
          },
        }
      );

      const step2 = createStep(1, 0);
      rerender({
        turnGroups: [createTurnGroup([step1]), createTurnGroup([step2])],
        nodeId: 1,
      });

      rerender({
        turnGroups: [createTurnGroup([step1])],
        nodeId: 2,
      });

      act(() => {
        jest.advanceTimersByTime(200);
      });

      // Only one step for new nodeId
      expect(result.current.pacedTurnGroups.length).toBe(1);
    });
  });
  test("restored steps skip pacing while new steps retain it", () => {
    const first = createStep(0, 0);
    const second = createStep(1, 0);
    const third = createStep(2, 0);
    const restored = new Map([
      [first.key, 0],
      [second.key, 0],
    ]);
    const { result, rerender } = renderHook(
      ({ groups }) => usePacedTurnGroups(groups, [], false, 1, false, restored),
      {
        initialProps: {
          groups: [createTurnGroup([first]), createTurnGroup([second])],
        },
      }
    );
    expect(result.current.pacedTurnGroups).toHaveLength(2);
    rerender({
      groups: [
        createTurnGroup([first]),
        createTurnGroup([second]),
        createTurnGroup([third]),
      ],
    });
    expect(result.current.pacedTurnGroups).toHaveLength(2);
    act(() => jest.advanceTimersByTime(200));
    expect(result.current.pacedTurnGroups).toHaveLength(3);
  });
});
