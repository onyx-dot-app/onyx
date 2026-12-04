import { getToolKey } from "@/lib/timeline/chat/message/messageComponents/toolDisplayHelpers";
import { useRef, useState, useEffect, useCallback } from "react";
import { PacketType } from "@/app/app/services/streamingModels";
import { GroupedPacket } from "@/lib/timeline/chat/hooks/packetProcessor";
import { TurnGroup, TransformedStep } from "@/lib/timeline/chat/transformers";

// Delay between steps (ms)
const PACING_DELAY_MS = 200;
const NO_RESTORED_GROUPS: ReadonlyMap<string, number> = new Map();

/**
 * Tool START packet types used for categorizing steps
 * These determine the "type" of a step for pacing purposes
 */
const TOOL_START_PACKET_TYPES = new Set<PacketType>([
  PacketType.SEARCH_TOOL_START,
  PacketType.FETCH_TOOL_START,
  PacketType.PYTHON_TOOL_START,
  PacketType.CUSTOM_TOOL_START,
  PacketType.FILE_READER_START,
  PacketType.REASONING_START,
  PacketType.IMAGE_GENERATION_TOOL_START,
  PacketType.DEEP_RESEARCH_PLAN_START,
  PacketType.RESEARCH_AGENT_START,
  PacketType.MEMORY_TOOL_START,
  PacketType.MEMORY_TOOL_NO_ACCESS,
  PacketType.EXEC_COMMAND_START,
  PacketType.WRITE_STDIN_START,
  PacketType.APPLY_PATCH_START,
  PacketType.POSTGRES_TOOL_START,
  PacketType.PUBLISH_FILES_START,
]);

/**
 * Get the primary packet type from a step's packets (first START packet)
 * Used to determine if a type transition occurred
 */
function getStepPacketType(step: TransformedStep): PacketType | null {
  for (const packet of step.packets) {
    if (TOOL_START_PACKET_TYPES.has(packet.obj.type as PacketType)) {
      return packet.obj.type as PacketType;
    }
  }
  return null;
}

/**
 * Internal pacing state stored in ref (not triggering re-renders)
 */
interface PacingState {
  // Tracking revealed content
  revealedStepKeys: Set<string>;
  lastRevealedPacketType: PacketType | null;

  // Queued content
  pendingSteps: TransformedStep[];

  // Timer
  pacingTimer: ReturnType<typeof setTimeout> | null;

  // Flags
  toolPacingComplete: boolean;
  stopPacketSeen: boolean;

  // Track nodeId for reset detection
  nodeId: string | null;
}

/** What render reads of the pacing state; the effects publish it. */
interface RevealSnapshot {
  nodeId: string;
  revealedStepKeys: ReadonlySet<string>;
  toolPacingComplete: boolean;
}

function createRevealSnapshot(nodeId: string): RevealSnapshot {
  return { nodeId, revealedStepKeys: new Set(), toolPacingComplete: false };
}

function createInitialPacingState(nodeId: string): PacingState {
  return {
    revealedStepKeys: new Set(),
    lastRevealedPacketType: null,
    pendingSteps: [],
    pacingTimer: null,
    toolPacingComplete: false,
    stopPacketSeen: false,
    nodeId,
  };
}

/**
 * Hook that adds pacing delays between steps during streaming.
 * Creates visual breathing room between agent activities.
 *
 * Architecture:
 * - Pacing state in ref: the effects and the timer work on it
 * - Render reads a snapshot of it, which the effects publish to state
 * - Timer-based delays: 200ms between all steps
 *
 * @param toolTurnGroups - Turn groups from packet processor
 * @param displayGroups - Display content groups (MESSAGE_START/DELTA)
 * @param stopPacketSeen - Whether STOP packet has been received
 * @param nodeId - Message node ID for reset detection
 * @param finalAnswerComing - Whether message content is streaming
 */
export function usePacedTurnGroups(
  toolTurnGroups: TurnGroup[],
  displayGroups: GroupedPacket[],
  stopPacketSeen: boolean,
  nodeId: number,
  finalAnswerComing: boolean,
  restoredGroups: ReadonlyMap<string, number> = NO_RESTORED_GROUPS
): {
  pacedTurnGroups: TurnGroup[];
  pacedDisplayGroups: GroupedPacket[];
  pacedFinalAnswerComing: boolean;
} {
  // Stable nodeId string for comparison
  const nodeIdStr = String(nodeId);

  // Ref-based pacing state (no re-renders)
  const stateRef = useRef<PacingState>(createInitialPacingState(nodeIdStr));

  // Track previous finalAnswerComing to detect tool-after-message transitions
  const prevFinalAnswerComingRef = useRef(finalAnswerComing);

  const [timerTrigger, setTimerTrigger] = useState(0);
  const [published, setPublished] = useState<RevealSnapshot>(() =>
    createRevealSnapshot(nodeIdStr)
  );
  const hasNodeChanged = published.nodeId !== nodeIdStr;
  const state = hasNodeChanged ? createRevealSnapshot(nodeIdStr) : published;

  // Copies the ref state for render. Keys are only added until a node
  // change, so the count tells whether they changed.
  const publish = useCallback(() => {
    const current = stateRef.current;
    const next: RevealSnapshot = {
      nodeId: current.nodeId ?? "",
      revealedStepKeys: new Set(current.revealedStepKeys),
      toolPacingComplete: current.toolPacingComplete,
    };
    setPublished((prev) =>
      prev.nodeId === next.nodeId &&
      prev.toolPacingComplete === next.toolPacingComplete &&
      prev.revealedStepKeys.size === next.revealedStepKeys.size
        ? prev
        : next
    );
  }, []);

  // Bypass pacing for completed messages (old messages loaded from history)
  // If stopPacketSeen is true on first render, return everything immediately
  const shouldBypassPacing =
    stopPacketSeen &&
    state.revealedStepKeys.size === 0 &&
    toolTurnGroups.length > 0;

  // Handle revealing the next pending step
  // Reveals ONE step per timer fire, always with delay between steps
  const revealNextPendingStep = useCallback(() => {
    const state = stateRef.current;

    if (state.pendingSteps.length > 0) {
      const stepToReveal = state.pendingSteps.shift()!;
      state.revealedStepKeys.add(stepToReveal.key);
      state.lastRevealedPacketType = getStepPacketType(stepToReveal);

      // Schedule next step if more pending (always delay, regardless of type)
      if (state.pendingSteps.length > 0) {
        setTimerTrigger((t) => t + 1);
        publish();
        return;
      }
    }

    // No more pending steps - pacing complete
    state.toolPacingComplete = true;
    state.pacingTimer = null;
    publish();
  }, [publish]);

  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- cancels the previous node’s pending timer and resets its playback queue
  useEffect(() => {
    if (stateRef.current.nodeId === nodeIdStr) {
      return;
    }

    if (stateRef.current.pacingTimer) {
      clearTimeout(stateRef.current.pacingTimer);
    }

    stateRef.current = createInitialPacingState(nodeIdStr);
    prevFinalAnswerComingRef.current = finalAnswerComing;
    publish();
  }, [finalAnswerComing, nodeIdStr, publish]);

  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- schedules the next queued step and cancels its timer on cleanup
  useEffect(() => {
    const state = stateRef.current;

    if (
      shouldBypassPacing ||
      state.pendingSteps.length === 0 ||
      state.pacingTimer
    ) {
      return;
    }

    const timer = setTimeout(() => {
      if (stateRef.current.pacingTimer === timer) {
        stateRef.current.pacingTimer = null;
      }
      revealNextPendingStep();
    }, PACING_DELAY_MS);

    state.pacingTimer = timer;

    return () => {
      clearTimeout(timer);
      if (stateRef.current.pacingTimer === timer) {
        stateRef.current.pacingTimer = null;
      }
    };
  }, [revealNextPendingStep, shouldBypassPacing, timerTrigger]);

  // Process incoming turn groups
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- feeds incoming tool groups to the timed playback queue
  useEffect(() => {
    // Skip processing when bypassing pacing
    if (shouldBypassPacing) return;

    const state = stateRef.current;

    // Restored steps are already visible; retain their actual completion state.
    for (const turnGroup of toolTurnGroups) {
      for (const step of turnGroup.steps) {
        if (restoredGroups.has(step.groupKey)) {
          state.revealedStepKeys.add(step.key);
        }
      }
    }
    state.pendingSteps = state.pendingSteps.filter(
      (step) => !restoredGroups.has(step.groupKey)
    );

    // Detect tool-after-message transition: message was showing, now tools are starting
    // Reset toolPacingComplete to hide display until new tools finish pacing
    if (prevFinalAnswerComingRef.current && !finalAnswerComing) {
      state.toolPacingComplete = false;
    }
    prevFinalAnswerComingRef.current = finalAnswerComing;

    // Handle STOP packet - flush everything immediately
    if (stopPacketSeen && !state.stopPacketSeen) {
      state.stopPacketSeen = true;

      // Clear any pending timer
      if (state.pacingTimer) {
        clearTimeout(state.pacingTimer);
        state.pacingTimer = null;
      }

      // Reveal all pending steps immediately
      for (const step of state.pendingSteps) {
        state.revealedStepKeys.add(step.key);
      }
      state.pendingSteps = [];
      state.toolPacingComplete = true;

      publish();
      return;
    }

    // Collect all steps from turn groups
    const allSteps: TransformedStep[] = [];
    for (const turnGroup of toolTurnGroups) {
      for (const step of turnGroup.steps) {
        allSteps.push(step);
      }
    }

    // Find new steps (not yet revealed or pending)
    const newSteps: TransformedStep[] = [];
    const pendingKeys = new Set(state.pendingSteps.map((s) => s.key));

    for (const step of allSteps) {
      if (!state.revealedStepKeys.has(step.key) && !pendingKeys.has(step.key)) {
        newSteps.push(step);
      }
    }

    if (newSteps.length === 0) {
      // If there are no tool steps at all, mark pacing complete immediately
      // This allows tool-less responses to render their displayGroups
      if (allSteps.length === 0 && !state.toolPacingComplete) {
        state.toolPacingComplete = true;
        publish();
        return;
      }

      // Check if all steps are revealed (no pending, no new)
      if (
        state.pendingSteps.length === 0 &&
        !state.pacingTimer &&
        allSteps.length > 0
      ) {
        const allRevealed = allSteps.every((s) =>
          state.revealedStepKeys.has(s.key)
        );
        if (allRevealed && !state.toolPacingComplete) {
          state.toolPacingComplete = true;
        }
      }
      publish();
      return;
    }

    // Process new steps
    for (const step of newSteps) {
      const stepType = getStepPacketType(step);

      // First step ever - reveal immediately
      if (
        state.revealedStepKeys.size === 0 &&
        state.pendingSteps.length === 0
      ) {
        state.revealedStepKeys.add(step.key);
        state.lastRevealedPacketType = stepType;
        continue;
      }

      // All subsequent steps - queue for paced reveal
      state.pendingSteps.push(step);

      // Start timer if not already running
      if (!state.pacingTimer && state.pendingSteps.length === 1) {
        setTimerTrigger((t) => t + 1);
      }
    }

    // Mark pacing incomplete while we have pending steps or timer
    if (state.pendingSteps.length > 0 || state.pacingTimer) {
      state.toolPacingComplete = false;
    }
    // Render reads restored keys and pacing changes from the snapshot.
    publish();
  }, [
    toolTurnGroups,
    restoredGroups,
    stopPacketSeen,
    finalAnswerComing,
    publish,
    shouldBypassPacing,
    // Re-process after the node-change reset so the fresh state's first step
    // reveals immediately even when the group identities are unchanged.
    nodeIdStr,
  ]);

  // Build paced turn groups from revealed step keys
  const buildPacedTurnGroups = (): TurnGroup[] => {
    // Bypass: return all turn groups immediately
    if (shouldBypassPacing) return toolTurnGroups;

    const result: TurnGroup[] = [];
    for (const turnGroup of toolTurnGroups) {
      const revealedSteps = turnGroup.steps.filter(
        (step) =>
          state.revealedStepKeys.has(step.key) ||
          restoredGroups.has(step.groupKey)
      );
      if (revealedSteps.length > 0) {
        result.push({
          turnIndex: turnGroup.turnIndex,
          steps: revealedSteps,
        });
      }
    }
    return result;
  };
  const result = buildPacedTurnGroups();

  // Stabilize: reuse previous TurnGroup objects when their content hasn't changed.
  // This preserves referential equality for completed groups, preventing
  // unnecessary re-renders in downstream components (e.g. SearchChipList).
  // Packets are immutable stream objects, so a step whose last packet is the
  // same object has the same content. A code mode call can get a new report
  // with the same packet count, so the count alone does not tell.
  const [previousPaced, setPreviousPaced] = useState<{
    nodeId: string;
    groups: TurnGroup[];
  }>({ nodeId: nodeIdStr, groups: [] });
  const prev = previousPaced.nodeId === nodeIdStr ? previousPaced.groups : [];
  let pacedTurnGroups = result;
  if (!shouldBypassPacing && prev.length === result.length) {
    let allMatch = true;
    for (let i = 0; i < result.length; i++) {
      const oldGroup = prev[i]!;
      const newGroup = result[i]!;
      if (
        oldGroup.turnIndex === newGroup.turnIndex &&
        oldGroup.steps.length === newGroup.steps.length &&
        oldGroup.steps.every((s, j) => {
          const next = newGroup.steps[j]!;
          return (
            s === next ||
            (s.key === next.key &&
              s.streamPackets.length === next.streamPackets.length &&
              s.streamPackets.at(-1) === next.streamPackets.at(-1))
          );
        })
      ) {
        // Reuse old object reference for this group
        result[i] = oldGroup;
      } else {
        allMatch = false;
      }
    }
    if (allMatch) {
      // Every group matched — return the exact same array reference
      pacedTurnGroups = prev;
    }
  }
  if (
    previousPaced.nodeId !== nodeIdStr ||
    previousPaced.groups !== pacedTurnGroups
  ) {
    setPreviousPaced({ nodeId: nodeIdStr, groups: pacedTurnGroups });
  }

  // Only return display groups when tool pacing is complete (or bypassing).
  // Also bypass when stop packet is already seen (e.g. history reload of stopped messages)
  // to avoid the display staying blank while waiting for pacing to complete.
  const pacedDisplayGroups =
    shouldBypassPacing || state.toolPacingComplete || stopPacketSeen
      ? displayGroups
      : displayGroups.filter((group) =>
          restoredGroups.has(getToolKey(group.turn_index, group.tab_index))
        );

  // Paced signals for header state consistency
  // Only signal finalAnswerComing when tool pacing is complete (or bypassing)
  const pacedFinalAnswerComing =
    (pacedDisplayGroups.length > 0 ||
      shouldBypassPacing ||
      state.toolPacingComplete) &&
    finalAnswerComing;

  return {
    pacedTurnGroups,
    pacedDisplayGroups,
    pacedFinalAnswerComing,
  };
}
