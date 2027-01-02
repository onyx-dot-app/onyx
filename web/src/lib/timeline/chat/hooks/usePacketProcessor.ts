// The packet cursor makes replays idempotent. Consumers need the state in the same commit.
import { useRef, useState, useMemo, useCallback } from "react";
import {
  Packet,
  PacketType,
  StreamingCitation,
  StopReason,
} from "@/app/app/services/streamingModels";
import { CitationMap } from "@/app/app/types";
import { OnyxDocument } from "@/lib/search/types";
import {
  ProcessorState,
  PlacedOutput,
  PlacedPublishedFile,
  GroupedPacket,
  createInitialState,
  processPackets,
} from "@/lib/timeline/chat/hooks/packetProcessor";
import { getToolKey } from "@/lib/timeline/chat/message/messageComponents/toolDisplayHelpers";
import { isMentionCallGroup } from "@/lib/timeline/chat/renderers/agent/mentionAnswers";
import {
  expandCodeModeSteps,
  transformPacketGroups,
  groupStepsByTurn,
  TurnGroup,
} from "@/lib/timeline/chat/transformers";

export interface UsePacketProcessorResult {
  toolGroups: GroupedPacket[];
  /** The final answer: message text after the last tool step. */
  displayGroups: GroupedPacket[];
  /**
   * Message text that a later tool step follows. It renders in place, between
   * the steps, without waiting for the final answer.
   */
  interimDisplayGroups: GroupedPacket[];
  /** The calls that run the agents the question named. Each shows as an
   * answer of its own, not as a step. */
  mentionGroups: GroupedPacket[];
  toolTurnGroups: TurnGroup[];
  /** A code mode program works between tool calls; it has no step. */
  codeModeWorking: boolean;
  citations: StreamingCitation[];
  citationMap: CitationMap;
  documentMap: Map<string, OnyxDocument>;

  stopPacketSeen: boolean;
  stopReason: StopReason | undefined;
  /** The response summarized the chat's older messages while it ran. */
  contextCompacted: boolean;
  /** Packets through the latest accepted user message. */
  acceptedPacketCount: number;
  /** Images and visuals, each placed at the call that made it. */
  placedOutputs: PlacedOutput[];
  publishedFiles: PlacedPublishedFile[];
  /** The skills that each skill file tool call saved, in arrival order. */
  savedSkillIds: string[];
  /** The artifacts that the agent's calls hosted as pages. */
  hostedPageIds: string[];
  finalAnswerComing: boolean;
  toolProcessingDuration: number | undefined;

  isComplete: boolean;

  onRenderComplete: () => void;
  markAllToolsDisplayed: () => void;
}

/**
 * Hook for processing streaming packets in AgentMessage.
 *
 * Architecture:
 * - Processor state in ref: incremental processing, synchronous, no double render
 * - Only true UI state: renderComplete (set by callback), forceShowAnswer (override)
 * - Everything else derived from packets
 *
 * Key insight: finalAnswerComing and stopPacketSeen are DERIVED from packets,
 * not independent state. Only renderComplete needs useState.
 */
export function usePacketProcessor(
  rawPackets: Packet[],
  nodeId: number
): UsePacketProcessorResult {
  const stateRef = useRef<ProcessorState>(createInitialState(nodeId));

  // Only TRUE UI state: "has renderer finished?"
  const [renderComplete, setRenderComplete] = useState(false);

  const [forceShowAnswer, setForceShowAnswer] = useState(false);

  // The last processed packet. Streams append to the array; a replay or a
  // reload replaces it, so the packet at that index changes.
  const lastProcessedRef = useRef<Packet | undefined>(undefined);

  if (stateRef.current.nodeId !== nodeId) {
    stateRef.current = createInitialState(nodeId);
    setRenderComplete(false);
    setForceShowAnswer(false);
  }

  const prevNextPacketIndex = stateRef.current.nextPacketIndex;
  const prevFinalAnswerComing = stateRef.current.finalAnswerComing;
  const previousDisplayGroup = stateRef.current.potentialDisplayGroups.at(-1);

  if (
    prevNextPacketIndex > rawPackets.length ||
    (prevNextPacketIndex > 0 &&
      rawPackets[prevNextPacketIndex - 1] !== lastProcessedRef.current)
  ) {
    stateRef.current = createInitialState(nodeId);
    // A render-phase update always renders again, so skip unchanged state.
    if (renderComplete) setRenderComplete(false);
    if (forceShowAnswer) setForceShowAnswer(false);
  }

  // Process packets synchronously (incremental) - only if new packets arrived
  if (rawPackets.length > stateRef.current.nextPacketIndex) {
    stateRef.current = processPackets(stateRef.current, rawPackets);
  }
  lastProcessedRef.current = rawPackets[stateRef.current.nextPacketIndex - 1];

  // Each new answer must finish rendering before the response toolbar appears.
  const latestDisplayGroup = stateRef.current.potentialDisplayGroups.at(-1);
  if (
    (prevFinalAnswerComing && !stateRef.current.finalAnswerComing) ||
    previousDisplayGroup?.turn_index !== latestDisplayGroup?.turn_index ||
    previousDisplayGroup?.tab_index !== latestDisplayGroup?.tab_index
  ) {
    setRenderComplete(false);
  }

  const state = stateRef.current;

  const effectiveFinalAnswerComing = state.finalAnswerComing || forceShowAnswer;
  const interimDisplayGroups = useMemo(() => {
    const userTurns = state.potentialDisplayGroups
      .filter(isUserMessageGroup)
      .map((group) => group.turn_index);
    return state.potentialDisplayGroups.filter(
      (group) =>
        !isUserMessageGroup(group) &&
        state.toolGroups.some(
          (tool) =>
            tool.turn_index > group.turn_index &&
            !userTurns.some(
              (turn) => turn > group.turn_index && turn < tool.turn_index
            )
        )
    );
  }, [state.potentialDisplayGroups, state.toolGroups]);
  const displayGroups = useMemo(() => {
    const answers = state.potentialDisplayGroups.filter(
      (group) => !interimDisplayGroups.includes(group)
    );
    if (effectiveFinalAnswerComing || state.toolGroups.length === 0) {
      return answers;
    }
    const acceptedThroughTurn =
      answers.findLast(isUserMessageGroup)?.turn_index ?? -1;
    return answers.filter((group) => group.turn_index <= acceptedThroughTurn);
  }, [
    effectiveFinalAnswerComing,
    state.toolGroups.length,
    state.potentialDisplayGroups,
    interimDisplayGroups,
  ]);

  const mentionGroups = useMemo(
    () => state.toolGroups.filter(isMentionCallGroup),
    [state.toolGroups]
  );
  const { toolTurnGroups, codeModeWorking } = useMemo(() => {
    const { steps, codeModeWorking } = expandCodeModeSteps(
      transformPacketGroups(
        state.toolGroups.filter(
          (group) =>
            !isMentionCallGroup(group) &&
            !state.steplessGroupKeys.has(
              getToolKey(group.turn_index, group.tab_index)
            )
        )
      )
    );
    return { toolTurnGroups: groupStepsByTurn(steps), codeModeWorking };
  }, [state.toolGroups, state.steplessGroupKeys]);

  const onRenderComplete = useCallback(() => {
    if (stateRef.current.finalAnswerComing) {
      setRenderComplete(true);
    }
  }, []);

  const markAllToolsDisplayed = useCallback(() => {
    setForceShowAnswer(true);
  }, []);

  return {
    toolGroups: state.toolGroups,
    displayGroups,
    interimDisplayGroups,
    mentionGroups,
    toolTurnGroups,
    codeModeWorking,
    citations: state.citations,
    citationMap: state.citationMap,
    documentMap: state.documentMap,

    stopPacketSeen: state.stopPacketSeen,
    stopReason: state.stopReason,
    contextCompacted: state.contextCompacted,
    acceptedPacketCount: state.acceptedPacketCount,
    placedOutputs: state.placedOutputs,
    publishedFiles: state.publishedFiles,
    savedSkillIds: state.savedSkillIds,
    hostedPageIds: state.hostedPageIds,
    finalAnswerComing: state.finalAnswerComing,
    toolProcessingDuration: state.toolProcessingDuration,

    isComplete:
      state.stopPacketSeen &&
      (renderComplete ||
        displayGroups.length === 0 ||
        displayGroups.at(-1)?.packets[0]?.obj.type === PacketType.USER_MESSAGE),

    onRenderComplete,
    markAllToolsDisplayed,
  };
}

function isUserMessageGroup(group: GroupedPacket): boolean {
  return group.packets[0]?.obj.type === PacketType.USER_MESSAGE;
}
