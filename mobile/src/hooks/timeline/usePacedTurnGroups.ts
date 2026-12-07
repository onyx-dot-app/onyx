import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { GroupedPacket } from "@/chat/messageProcessor";
import { PacketType } from "@/chat/streamingModels";
import { TransformedStep, TurnGroup } from "@/chat/timeline/transformers";

const PACING_DELAY_MS = 200;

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
]);

function getStepPacketType(step: TransformedStep): PacketType | null {
  for (const packet of step.packets) {
    if (TOOL_START_PACKET_TYPES.has(packet.obj.type as PacketType)) {
      return packet.obj.type as PacketType;
    }
  }
  return null;
}

interface PacingState {
  revealedStepKeys: Set<string>;
  lastRevealedPacketType: PacketType | null;
  pendingSteps: TransformedStep[];
  pacingTimer: ReturnType<typeof setTimeout> | null;
  toolPacingComplete: boolean;
  stopPacketSeen: boolean;
  nodeId: string | null;
}

function createInitialPacingState(): PacingState {
  return {
    revealedStepKeys: new Set(),
    lastRevealedPacketType: null,
    pendingSteps: [],
    pacingTimer: null,
    toolPacingComplete: false,
    stopPacketSeen: false,
    nodeId: null,
  };
}

export interface UsePacedTurnGroupsResult {
  pacedTurnGroups: TurnGroup[];
  pacedDisplayGroups: GroupedPacket[];
  pacedFinalAnswerComing: boolean;
}

export function usePacedTurnGroups(
  toolTurnGroups: TurnGroup[],
  displayGroups: GroupedPacket[],
  stopPacketSeen: boolean,
  nodeId: number,
  finalAnswerComing: boolean,
): UsePacedTurnGroupsResult {
  const stateRef = useRef<PacingState>(createInitialPacingState());

  const prevFinalAnswerComingRef = useRef(finalAnswerComing);

  const [revealedStepKeys, setRevealedStepKeys] = useState<Set<string>>(
    () => new Set(),
  );
  const [toolPacingComplete, setToolPacingComplete] = useState(false);

  const nodeIdStr = String(nodeId);

  const [prevNodeIdStr, setPrevNodeIdStr] = useState(nodeIdStr);
  if (prevNodeIdStr !== nodeIdStr) {
    setPrevNodeIdStr(nodeIdStr);
    setRevealedStepKeys(new Set());
    setToolPacingComplete(false);
  }

  const publish = useCallback(() => {
    const state = stateRef.current;
    setRevealedStepKeys(new Set(state.revealedStepKeys));
    setToolPacingComplete(state.toolPacingComplete);
  }, []);

  const revealNextPendingStepRef = useRef<() => void>(() => {});

  const revealNextPendingStep = useCallback(() => {
    const state = stateRef.current;

    if (state.pendingSteps.length > 0) {
      const stepToReveal = state.pendingSteps.shift()!;
      state.revealedStepKeys.add(stepToReveal.key);
      state.lastRevealedPacketType = getStepPacketType(stepToReveal);

      if (state.pendingSteps.length > 0) {
        state.pacingTimer = setTimeout(
          () => revealNextPendingStepRef.current(),
          PACING_DELAY_MS,
        );
        publish();
        return;
      }
    }

    state.toolPacingComplete = true;
    state.pacingTimer = null;
    publish();
  }, [publish]);

  useEffect(() => {
    revealNextPendingStepRef.current = revealNextPendingStep;
  }, [revealNextPendingStep]);

  const shouldBypassPacing =
    stopPacketSeen && revealedStepKeys.size === 0 && toolTurnGroups.length > 0;

  useEffect(() => {
    if (stateRef.current.nodeId !== nodeIdStr) {
      if (stateRef.current.pacingTimer) {
        clearTimeout(stateRef.current.pacingTimer);
      }
      stateRef.current = createInitialPacingState();
      stateRef.current.nodeId = nodeIdStr;
    }

    const state = stateRef.current;

    const bypassNow =
      stopPacketSeen &&
      state.revealedStepKeys.size === 0 &&
      toolTurnGroups.length > 0;
    if (bypassNow) return;

    if (prevFinalAnswerComingRef.current && !finalAnswerComing) {
      state.toolPacingComplete = false;
      setToolPacingComplete(false);
    }
    prevFinalAnswerComingRef.current = finalAnswerComing;

    if (stopPacketSeen && !state.stopPacketSeen) {
      state.stopPacketSeen = true;

      if (state.pacingTimer) {
        clearTimeout(state.pacingTimer);
        state.pacingTimer = null;
      }
      for (const step of state.pendingSteps) {
        state.revealedStepKeys.add(step.key);
      }
      state.pendingSteps = [];
      state.toolPacingComplete = true;

      publish();
      return;
    }

    const allSteps: TransformedStep[] = [];
    for (const turnGroup of toolTurnGroups) {
      for (const step of turnGroup.steps) {
        allSteps.push(step);
      }
    }

    const pendingKeys = new Set(state.pendingSteps.map((s) => s.key));
    const newSteps: TransformedStep[] = [];
    for (const step of allSteps) {
      if (!state.revealedStepKeys.has(step.key) && !pendingKeys.has(step.key)) {
        newSteps.push(step);
      }
    }

    if (newSteps.length === 0) {
      if (allSteps.length === 0 && !state.toolPacingComplete) {
        state.toolPacingComplete = true;
        publish();
        return;
      }

      if (
        state.pendingSteps.length === 0 &&
        !state.pacingTimer &&
        allSteps.length > 0
      ) {
        const allRevealed = allSteps.every((s) =>
          state.revealedStepKeys.has(s.key),
        );
        if (allRevealed && !state.toolPacingComplete) {
          state.toolPacingComplete = true;
          publish();
        }
      }
      return;
    }

    for (const step of newSteps) {
      const stepType = getStepPacketType(step);

      if (
        state.revealedStepKeys.size === 0 &&
        state.pendingSteps.length === 0
      ) {
        state.revealedStepKeys.add(step.key);
        state.lastRevealedPacketType = stepType;
        publish();
        continue;
      }

      state.pendingSteps.push(step);
      if (!state.pacingTimer && state.pendingSteps.length === 1) {
        state.pacingTimer = setTimeout(revealNextPendingStep, PACING_DELAY_MS);
      }
    }

    if (state.pendingSteps.length > 0 || state.pacingTimer) {
      state.toolPacingComplete = false;
      setToolPacingComplete(false);
    }
  }, [
    toolTurnGroups,
    stopPacketSeen,
    finalAnswerComing,
    nodeIdStr,
    revealNextPendingStep,
    publish,
  ]);

  useEffect(() => {
    return () => {
      if (stateRef.current.pacingTimer) {
        clearTimeout(stateRef.current.pacingTimer);
      }
    };
  }, []);

  const pacedTurnGroups = useMemo(() => {
    if (shouldBypassPacing) return toolTurnGroups;

    const result: TurnGroup[] = [];
    for (const turnGroup of toolTurnGroups) {
      const revealedSteps = turnGroup.steps.filter((step) =>
        revealedStepKeys.has(step.key),
      );
      if (revealedSteps.length > 0) {
        result.push({
          turnIndex: turnGroup.turnIndex,
          steps: revealedSteps,
          isParallel: revealedSteps.length > 1,
        });
      }
    }
    return result;
  }, [toolTurnGroups, revealedStepKeys, shouldBypassPacing]);

  const pacedDisplayGroups = useMemo(
    () =>
      shouldBypassPacing || toolPacingComplete || stopPacketSeen
        ? displayGroups
        : [],
    [shouldBypassPacing, toolPacingComplete, stopPacketSeen, displayGroups],
  );

  const pacedFinalAnswerComing = useMemo(
    () => (shouldBypassPacing || toolPacingComplete) && finalAnswerComing,
    [shouldBypassPacing, toolPacingComplete, finalAnswerComing],
  );

  return { pacedTurnGroups, pacedDisplayGroups, pacedFinalAnswerComing };
}
