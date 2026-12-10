import { approvalStoppedCall } from "@/lib/chat/toolApprovals";
import { GroupedPacket } from "@/lib/timeline/chat/hooks/packetProcessor";
import { isSpawnPacket } from "@/lib/timeline/chat/renderers/agent/agentTools";
import { constructCurrentFetchState } from "@/lib/timeline/chat/renderers/fetch/fetchStateUtils";
import {
  CodeModeProgram,
  NestedCall,
  failedProgramDelta,
  isGroupEndPacket,
  packetsByCall,
} from "@/lib/timeline/chat/packetHelpers";
import {
  type ExecEnd,
  isFailedCustomToolDelta,
  type Packet,
  PacketType,
  type ToolApprovalRequest,
} from "@/app/app/services/streamingModels";
import type {
  TimelineEntry,
  TimelineEntryStatus,
  TimelineGroup,
} from "@/lib/timeline/types";

/**
 * Transformed step data ready for rendering
 */
export interface TransformedStep {
  /** Unique key for React rendering */
  key: string;
  /** Key of the packet group the step's packets come from */
  groupKey: string;
  /** Turn index from packet placement */
  turnIndex: number;
  /** Tab index for parallel tools */
  tabIndex: number;
  /** The step's own packets, without the packets of nested calls */
  packets: GroupedPacket["packets"];
  /** Tool calls nested under the step, ordered by sub_turn_index */
  nestedCalls: NestedCall[];
  /** Every packet of the step, nested calls included, in stream order */
  streamPackets: GroupedPacket["streamPackets"];
  /** The program of a code mode step; null for other steps */
  codeMode: CodeModeProgram | null;
}

/**
 * One step of the timeline. The timeline is linear: steps that share a turn
 * (parallel tool calls) render one after another, not as tabs.
 */
export interface TurnGroup {
  turnIndex: number;
  steps: TransformedStep[];
}

/**
 * Transform a single GroupedPacket into step data
 */
export function transformPacketGroup(group: GroupedPacket): TransformedStep {
  const key = `${group.turn_index}-${group.tab_index}`;
  return {
    key,
    groupKey: key,
    turnIndex: group.turn_index,
    tabIndex: group.tab_index,
    packets: group.packets,
    nestedCalls: group.nestedCalls,
    streamPackets: group.streamPackets,
    codeMode: group.codeMode,
  };
}

/**
 * Transform all packet groups into step data
 */
export function transformPacketGroups(
  groups: GroupedPacket[]
): TransformedStep[] {
  return groups.map(transformPacketGroup);
}

/**
 * Orders steps by turn, then tab, and gives each step its own group. Parallel
 * calls keep their arrival order and render as separate steps.
 */
export function groupStepsByTurn(steps: TransformedStep[]): TurnGroup[] {
  return [...steps]
    .sort((a, b) => a.turnIndex - b.turnIndex || a.tabIndex - b.tabIndex)
    .map((step) => ({ turnIndex: step.turnIndex, steps: [step] }));
}

/**
 * A packet that shows its step failed. A failed step says so in its row
 * (`RunStep`), so a new error packet only needs a case here.
 */
function isFailurePacket(packet: Packet, interrupted: boolean): boolean {
  const obj = packet.obj;
  switch (obj.type) {
    case PacketType.ERROR:
      return true;
    case PacketType.PYTHON_TOOL_DELTA:
      return !!obj.stderr || isFailedExitCode(obj.exit_code);
    case PacketType.CODE_MODE_DELTA:
      return failedProgramDelta(packet) !== null;
    case PacketType.EXEC_END:
      return didExecFail(obj, interrupted);
    case PacketType.APPLY_PATCH_END:
    case PacketType.PUBLISH_FILES_END:
      return obj.error !== null;
    case PacketType.POSTGRES_TOOL_DOCUMENTS:
      return obj.error != null;
    // Auth, unreachable, blocked and HTTP errors of an external tool, and a
    // call rejected without details.
    case PacketType.CUSTOM_TOOL_DELTA:
      return isFailedCustomToolDelta(obj);
    default:
      return false;
  }
}

export function isFailedExitCode(exitCode: number | null | undefined): boolean {
  return exitCode != null && exitCode !== 0;
}

/** Input that holds Ctrl+C, e.g. to stop a running dev server. */
export function isInterruptInput(chars: string): boolean {
  return chars.includes("\u0003");
}

export function isExpectedInterrupt(
  end: ExecEnd | null,
  sentInterrupt: boolean
): boolean {
  return (
    sentInterrupt &&
    end !== null &&
    end.error === null &&
    end.completion === "exited" &&
    (end.exit_code === 130 || end.exit_code === -2)
  );
}

export function didExecFail(end: ExecEnd, sentInterrupt: boolean): boolean {
  if (end.error !== null || end.completion === "deadline_exceeded") return true;
  return (
    end.completion !== "canceled" &&
    !isExpectedInterrupt(end, sentInterrupt) &&
    (isFailedExitCode(end.exit_code) || end.completion === "signaled")
  );
}

/** The call sent Ctrl+C to a running process. */
function sendsInterrupt(packets: Packet[]): boolean {
  return packets.some(
    (packet) =>
      packet.obj.type === PacketType.WRITE_STDIN_START &&
      isInterruptInput(packet.obj.chars)
  );
}

/** The error that a call whose approval stopped it ends with. The call did
 *  not run, so it did not fail; its title says how its approval ended. */
function isNotRunError(packet: Packet): boolean {
  return (
    packet.obj.type === PacketType.ERROR ||
    packet.obj.type === PacketType.CUSTOM_TOOL_DELTA
  );
}

function chatStepStatus(packets: Packet[]): TimelineEntryStatus {
  const interrupted = sendsInterrupt(packets);
  const calls = packetsByCall(packets);
  if (calls.length === 0) return "streaming";
  const failed = calls.every((call) => {
    const notRun = approvalStoppedCall(call);
    return call.some(
      (packet) =>
        isFailurePacket(packet, interrupted) &&
        !(notRun && isNotRunError(packet))
    );
  });
  // A page fetch that ended without opening any of its URLs failed too.
  if (failed || constructCurrentFetchState(packets).failed) return "error";
  return calls.every((call) => call.some(isGroupEndPacket))
    ? "done"
    : "streaming";
}

/**
 * The status of a step's row, from the step's own packets. A step that never
 * closed counts as done once the stream ends, or as stopped when the user
 * stopped it.
 */
export function runStatus(
  packets: Packet[],
  stopPacketSeen: boolean,
  userStopped: boolean
): TimelineEntryStatus {
  const status = chatStepStatus(packets);
  if (!stopPacketSeen) return status;
  const closedByStop =
    status === "done" &&
    packets.some(
      (packet) =>
        packet.obj.type === PacketType.SECTION_END && packet.obj.synthetic
    );
  if (status !== "streaming" && !closedByStop) return status;
  return userStopped ? "stopped" : "done";
}

/** A chat step as a timeline entry. */
export function toChatTimelineEntry(
  step: TransformedStep
): TimelineEntry<TransformedStep> {
  return {
    id: step.key,
    status: chatStepStatus(step.packets),
    groupId: null,
    payload: step,
  };
}

export function toChatTimelineGroup(
  turnGroup: TurnGroup
): TimelineGroup<TransformedStep> {
  const entries = turnGroup.steps.map(toChatTimelineEntry);
  return {
    id: entries[0]?.id ?? String(turnGroup.turnIndex),
    entries,
    isParallel: false,
  };
}

export interface CodeModeTimeline {
  steps: TransformedStep[];
  /** A program runs between tool calls: an observation runs it (see
   * CodeModeProgram.running) and none of its cell's calls is in flight. The
   * running program has no step of its own, so only the timeline header
   * shows this. */
  codeModeWorking: boolean;
}

// Steps built for nested calls, reused while the call object, key and
// position are unchanged, so memoized step renderers skip them.
const callSteps = new WeakMap<NestedCall, TransformedStep>();

function callStep(
  call: NestedCall,
  key: string,
  groupKey: string,
  turnIndex: number
): TransformedStep {
  const cached = callSteps.get(call);
  if (
    cached &&
    cached.key === key &&
    cached.groupKey === groupKey &&
    cached.turnIndex === turnIndex
  ) {
    return cached;
  }
  const step: TransformedStep = {
    key,
    groupKey,
    turnIndex,
    tabIndex: 0,
    packets: call.packets,
    nestedCalls: [],
    streamPackets: call.packets,
    codeMode: null,
  };
  callSteps.set(call, step);
  return step;
}

/**
 * Shows code mode as the tool calls it makes. Each nested call of a program
 * becomes its own step, as a direct call would; the program itself has no
 * step, except one that failed before its cell made a call. A call is its
 * cell and sub_turn_index, as CodeModeRenderer in
 * backend/onyx/chat/renderer.py states: a later report replaces an earlier one
 * in place. A report of a running call
 * can hold only its start, so it replaces only a report with no more packets;
 * a complete report always replaces. Steps get sequential turn indices in
 * stream order; direct steps of one turn keep a shared index, so parallel
 * calls stay grouped.
 */
function isApprovalPacket(packet: Packet): boolean {
  return (
    packet.obj.type === PacketType.TOOL_APPROVAL_REQUEST ||
    packet.obj.type === PacketType.TOOL_APPROVAL_RESOLVED
  );
}

/** `call`, with the approval packets of `earlier` that it lacks first. They
 *  take the placement of `call`'s report, so the step reads them as packets
 *  of the same call. */
function withApprovalPackets(
  call: NestedCall,
  earlier: NestedCall
): NestedCall {
  const [first] = call.packets;
  if (first === undefined) return call;
  const has = new Set(
    call.packets.filter(isApprovalPacket).map((packet) => packetKey(packet))
  );
  const missing = earlier.packets
    .filter((packet) => isApprovalPacket(packet) && !has.has(packetKey(packet)))
    .map((packet) => ({ ...packet, placement: first.placement }));
  return missing.length === 0
    ? call
    : { ...call, packets: [...missing, ...call.packets] };
}

function packetKey(packet: Packet): string {
  return packet.obj.type === PacketType.TOOL_APPROVAL_REQUEST ||
    packet.obj.type === PacketType.TOOL_APPROVAL_RESOLVED
    ? `${packet.obj.type}:${packet.obj.approval_id}`
    : packet.obj.type;
}

/** A call's start, so the step of a request that no reported call shows
 *  reads as a call of the request's tool. */
function requestStart(request: ToolApprovalRequest): Packet["obj"] {
  return {
    type: PacketType.CUSTOM_TOOL_START,
    tool_name: request.tool_name,
    display_name: request.display_name,
  };
}

/**
 * A program's own approval requests sit at the program's placement when no
 * reported call holds them: a suspended response replays a waiting call's
 * request there, since the program has not reported the call yet. Each such
 * request goes on a running call of its tool in the same cell, or else on a
 * step of its own, so the step of the call shows the request's state. A
 * background agent's request stays on the call that started the agent.
 */
function attachProgramRequests(
  steps: TransformedStep[],
  out: TransformedStep[],
  slotByKey: Map<
    string,
    { index: number; turnIndex: number; cellKey: string; call: NestedCall }
  >,
  cellKeys: Map<number, string>
): void {
  const shown = new Set(
    out.flatMap((step) =>
      step.packets.filter(isApprovalPacket).map((packet) => packetKey(packet))
    )
  );
  for (const step of steps) {
    const program = step.codeMode;
    if (program === null) continue;
    const cellKey =
      (program.cellId === null ? undefined : cellKeys.get(program.cellId)) ??
      step.key;
    for (const packet of step.packets) {
      const request = packet.obj;
      if (
        request.type !== PacketType.TOOL_APPROVAL_REQUEST ||
        request.agent_name !== null ||
        shown.has(packetKey(packet))
      )
        continue;
      shown.add(packetKey(packet));
      const own = step.packets.filter(
        (other) =>
          (other.obj.type === PacketType.TOOL_APPROVAL_REQUEST ||
            other.obj.type === PacketType.TOOL_APPROVAL_RESOLVED) &&
          other.obj.approval_id === request.approval_id
      );
      const slot = Array.from(slotByKey.values()).find(
        (candidate) =>
          candidate.cellKey === cellKey &&
          !candidate.call.complete &&
          !candidate.call.packets.some(isApprovalPacket) &&
          candidate.call.packets.some(
            (callPacket) =>
              callPacket.obj.type === PacketType.CUSTOM_TOOL_START &&
              callPacket.obj.tool_name === request.tool_name
          )
      );
      if (slot !== undefined) {
        const reported = withApprovalPackets(slot.call, {
          ...slot.call,
          packets: own,
        });
        slot.call = reported;
        out[slot.index] = callStep(
          reported,
          out[slot.index]!.key,
          out[slot.index]!.groupKey,
          slot.turnIndex
        );
        continue;
      }
      const placement = { ...packet.placement, sub_turn_index: null };
      const packets: Packet[] = [
        { placement, obj: requestStart(request) },
        ...own.map((other) => ({ ...other, placement })),
      ];
      out.push({
        key: `${cellKey}-request-${request.approval_id}`,
        groupKey: step.groupKey,
        turnIndex: Math.max(-1, ...out.map((other) => other.turnIndex)) + 1,
        tabIndex: 0,
        packets,
        nestedCalls: [],
        streamPackets: packets,
        codeMode: null,
      });
    }
  }
}

export function expandCodeModeSteps(
  steps: TransformedStep[]
): CodeModeTimeline {
  const out: TransformedStep[] = [];
  // Where each call's step sits in `out`, the turn index it got first, its
  // cell, and the report it shows.
  const slotByKey = new Map<
    string,
    { index: number; turnIndex: number; cellKey: string; call: NestedCall }
  >();
  const directTurns = new Map<number, number>();
  // The key of each cell's first step; the keys of its calls derive from it.
  const cellKeys = new Map<number, string>();
  const runningCells = new Set<string>();
  const cellsWithCalls = new Set<string>();
  let nextTurn = 0;

  for (const step of steps) {
    const program = step.codeMode;
    if (program === null) {
      let turn = directTurns.get(step.turnIndex);
      if (turn === undefined) {
        turn = nextTurn++;
        directTurns.set(step.turnIndex, turn);
      }
      out.push(turn === step.turnIndex ? step : { ...step, turnIndex: turn });
      continue;
    }

    const cellId = program.cellId;
    const cellKey =
      (cellId === null ? undefined : cellKeys.get(cellId)) ?? step.key;
    if (cellId !== null) cellKeys.set(cellId, cellKey);
    if (program.running) {
      runningCells.add(cellKey);
    } else {
      runningCells.delete(cellKey);
    }

    if (step.nestedCalls.length > 0) cellsWithCalls.add(cellKey);
    // Without a call, nothing else shows that the program failed.
    if (program.failed && !cellsWithCalls.has(cellKey)) {
      const turn = nextTurn++;
      out.push(turn === step.turnIndex ? step : { ...step, turnIndex: turn });
    }

    for (const call of step.nestedCalls) {
      const key = `${cellKey}-${call.subTurnIndex}`;
      const slot = slotByKey.get(key);
      if (slot === undefined) {
        const turnIndex = nextTurn++;
        slotByKey.set(key, {
          index: out.length,
          turnIndex,
          cellKey,
          call,
        });
        out.push(callStep(call, key, step.groupKey, turnIndex));
      } else if (
        call.complete ||
        call.packets.length >= slot.call.packets.length
      ) {
        // A later report of the call keeps the call's approval packets,
        // which can arrive on the card of an earlier report.
        const reported = withApprovalPackets(call, slot.call);
        slot.call = reported;
        out[slot.index] = callStep(
          reported,
          key,
          step.groupKey,
          slot.turnIndex
        );
      }
    }
  }

  attachProgramRequests(steps, out, slotByKey, cellKeys);

  const slots = Array.from(slotByKey.values());
  const codeModeWorking = Array.from(runningCells).some((cellKey) =>
    slots.every((slot) => slot.cellKey !== cellKey || slot.call.complete)
  );
  return { steps: out, codeModeWorking };
}

/**
 * Consecutive subagent spawns of a run as one step, which renders as one
 * subagent card, as T3 Code groups them. Parallel calls can take their own
 * turns, so the turn does not split them. A lone spawn keeps its own step.
 */
export function groupSpawnSteps(steps: TransformedStep[]): TransformedStep[] {
  const grouped: TransformedStep[] = [];
  let spawns: TransformedStep[] = [];
  const flush = () => {
    const [first] = spawns;
    if (first && spawns.length > 1)
      grouped.push({
        ...first,
        key: `${first.key}-agents`,
        packets: spawns.flatMap((step) => step.packets),
        nestedCalls: spawns.flatMap((step) => step.nestedCalls),
        streamPackets: spawns.flatMap((step) => step.streamPackets),
      });
    else grouped.push(...spawns);
    spawns = [];
  };
  for (const step of steps) {
    if (step.packets.some(isSpawnPacket)) {
      spawns.push(step);
      continue;
    }
    flush();
    grouped.push(step);
  }
  flush();
  return grouped;
}
