// Pure incremental packet -> state reducer for one assistant message (faithful port of web's
// packetProcessor). Advances a cursor, groups packets into timeline steps by turn/tab, synthesizes
// SECTION_END so a step reads complete, and keeps the 9a citations/documents/completion tracking.

import {
  CitationMap,
  SearchDoc,
  StreamingCitation,
} from "@/chat/contracts/documents";
import {
  CitationInfo,
  CODE_INTERPRETER_TOOL_TYPES,
  FetchToolDocuments,
  GeneratedImage,
  ImageGenerationToolDelta,
  MessageStart,
  Packet,
  PacketType,
  SearchToolDocumentsDelta,
  Stop,
  StopReason,
  SHOW_WIDGET_TOOL_TYPE,
} from "@/chat/streamingModels";
import {
  isActualToolCallPacket,
  isDisplayPacket,
  isToolPacket,
} from "@/chat/timeline/packetUtils";
import {
  CodeModeProgram,
  isCodeModePacket,
  isGroupEndPacket,
  isNestedPacket,
  NestedCall,
  nestedCallSnapshot,
  nextCodeModeProgram,
} from "@/chat/timeline/packetHelpers";
import { parseToolKey } from "@/chat/timeline/toolDisplay";

export interface WidgetContent {
  title: string;
  code: string;
  status: "streaming" | "complete" | "stopped" | "failed";
}

export interface ProcessedMessageState {
  nodeId: number;
  nextPacketIndex: number; // cursor — process only packets past this index
  // The packet at nextPacketIndex - 1. Streams append the same objects; a replay or a reload
  // brings new ones, which restarts processing.
  lastPacket: Packet | null;

  citationMap: CitationMap;
  citations: StreamingCitation[];
  seenCitationDocIds: Set<string>;

  documentMap: Map<string, SearchDoc>;

  groupedPacketsMap: Map<string, Packet[]>;
  nestedCallsMap: Map<string, Map<number, Packet[]>>;
  seenGroupKeys: Set<string>;
  groupKeysWithSectionEnd: Set<string>;
  startedToolGroupKeys: Set<string>;
  codeModePrograms: Map<string, CodeModeProgram>;
  toolGroupKeys: Set<string>;
  displayGroupKeys: Set<string>;

  generatedImages: GeneratedImage[];
  widgets: Map<string, WidgetContent & { turnIndex: number }>;
  steplessGroupKeys: Set<string>;

  finalAnswerComing: boolean;
  stopPacketSeen: boolean;
  isComplete: boolean; // saw MESSAGE_END or STOP; drives CitedSources
  stopReason: StopReason | undefined;
  toolProcessingDuration: number | undefined;

  toolGroups: GroupedPacket[];
  potentialDisplayGroups: GroupedPacket[];
}

export interface GroupedPacket {
  turn_index: number;
  tab_index: number;
  // The group's own packets, without the packets of nested calls. Step kind, renderer, header,
  // and end read only these.
  packets: Packet[];
  nestedCalls: NestedCall[];
  // The program of a code mode group; null for other groups.
  codeMode: CodeModeProgram | null;
}

export function createInitialState(nodeId: number): ProcessedMessageState {
  return {
    nodeId,
    nextPacketIndex: 0,
    lastPacket: null,
    citationMap: {},
    citations: [],
    seenCitationDocIds: new Set(),
    documentMap: new Map(),
    groupedPacketsMap: new Map(),
    nestedCallsMap: new Map(),
    seenGroupKeys: new Set(),
    groupKeysWithSectionEnd: new Set(),
    startedToolGroupKeys: new Set(),
    codeModePrograms: new Map(),
    toolGroupKeys: new Set(),
    displayGroupKeys: new Set(),
    generatedImages: [],
    widgets: new Map(),
    steplessGroupKeys: new Set(),
    finalAnswerComing: false,
    stopPacketSeen: false,
    isComplete: false,
    stopReason: undefined,
    toolProcessingDuration: undefined,
    toolGroups: [],
    potentialDisplayGroups: [],
  };
}

export function getGroupKey(packet: Packet): string {
  const turnIndex = packet.placement.turn_index;
  const tabIndex = packet.placement.tab_index ?? 0;
  return `${turnIndex}-${tabIndex}`;
}

// Synthetic SECTION_END so the group's renderer reads complete. Idempotent; omits sub_turn_index
// (parent-level), which research/coding completion checks require.
function injectSectionEnd(
  state: ProcessedMessageState,
  groupKey: string,
): void {
  if (state.groupKeysWithSectionEnd.has(groupKey)) {
    return;
  }

  const { turn_index, tab_index } = parseToolKey(groupKey);
  const syntheticPacket: Packet = {
    placement: { turn_index, tab_index },
    obj: { type: PacketType.SECTION_END },
  };

  const existingGroup = state.groupedPacketsMap.get(groupKey);
  if (existingGroup) {
    existingGroup.push(syntheticPacket);
  }
  state.groupKeysWithSectionEnd.add(groupKey);
}

const CONTENT_PACKET_TYPES_SET = new Set<PacketType>([
  PacketType.MESSAGE_START,
  PacketType.SEARCH_TOOL_START,
  PacketType.IMAGE_GENERATION_TOOL_START,
  PacketType.PYTHON_TOOL_START,
  PacketType.TOOL_CALL_ARGUMENT_DELTA,
  PacketType.CUSTOM_TOOL_START,
  PacketType.FILE_READER_START,
  PacketType.WIDGET_GUIDE_START,
  PacketType.SHOW_WIDGET_START,
  PacketType.FETCH_TOOL_START,
  PacketType.MEMORY_TOOL_START,
  PacketType.MEMORY_TOOL_NO_ACCESS,
  PacketType.REASONING_START,
  PacketType.DEEP_RESEARCH_PLAN_START,
  PacketType.RESEARCH_AGENT_START,
]);

function hasContentPackets(packets: Packet[]): boolean {
  return packets.some((packet) => {
    if (isCodeModePacket(packet)) return true;
    const type = packet.obj.type as PacketType;
    if (packet.obj.type === PacketType.TOOL_CALL_ARGUMENT_DELTA) {
      return (
        packet.obj.tool_type === CODE_INTERPRETER_TOOL_TYPES.PYTHON ||
        packet.obj.tool_type === SHOW_WIDGET_TOOL_TYPE
      );
    }
    return CONTENT_PACKET_TYPES_SET.has(type);
  });
}

const FINAL_ANSWER_PACKET_TYPES_SET = new Set<PacketType>([
  PacketType.MESSAGE_START,
  PacketType.MESSAGE_DELTA,
]);

function handleTurnTransition(
  state: ProcessedMessageState,
  packet: Packet,
): void {
  const currentTurnIndex = packet.placement.turn_index;

  const previousTurnIndices = new Set(
    Array.from(state.seenGroupKeys).map((key) => parseToolKey(key).turn_index),
  );

  const isNewTurnIndex = !previousTurnIndices.has(currentTurnIndex);

  if (isNewTurnIndex && state.seenGroupKeys.size > 0) {
    state.seenGroupKeys.forEach((prevGroupKey) => {
      if (!state.groupKeysWithSectionEnd.has(prevGroupKey)) {
        injectSectionEnd(state, prevGroupKey);
      }
    });
  }
}

function upsertDocuments(
  state: ProcessedMessageState,
  documents: SearchDoc[] | null | undefined,
): void {
  if (!documents) return;
  for (const doc of documents) {
    if (doc.document_id) {
      state.documentMap.set(doc.document_id, doc);
    }
  }
}

function handleCitationPacket(
  state: ProcessedMessageState,
  packet: Packet,
): void {
  if (packet.obj.type !== PacketType.CITATION_INFO) {
    return;
  }

  const citationInfo = packet.obj as CitationInfo;
  state.citationMap[citationInfo.citation_number] = citationInfo.document_id;

  if (!state.seenCitationDocIds.has(citationInfo.document_id)) {
    state.seenCitationDocIds.add(citationInfo.document_id);
    state.citations.push({
      citation_num: citationInfo.citation_number,
      document_id: citationInfo.document_id,
    });
  }
}

function handleDocumentPacket(
  state: ProcessedMessageState,
  packet: Packet,
): void {
  if (packet.obj.type === PacketType.SEARCH_TOOL_DOCUMENTS_DELTA) {
    upsertDocuments(state, (packet.obj as SearchToolDocumentsDelta).documents);
  } else if (packet.obj.type === PacketType.FETCH_TOOL_DOCUMENTS) {
    upsertDocuments(state, (packet.obj as FetchToolDocuments).documents);
  } else if (packet.obj.type === PacketType.MESSAGE_START) {
    upsertDocuments(state, (packet.obj as MessageStart).final_documents);
  }
}

function handleImagePacket(state: ProcessedMessageState, packet: Packet): void {
  if (packet.obj.type !== PacketType.IMAGE_GENERATION_TOOL_DELTA) return;
  const seenFileIds = new Set(state.generatedImages.map((i) => i.file_id));
  const newImages: GeneratedImage[] = [];
  for (const image of (packet.obj as ImageGenerationToolDelta).images) {
    if (seenFileIds.has(image.file_id)) continue;
    seenFileIds.add(image.file_id);
    newImages.push(image);
  }
  if (newImages.length > 0) {
    // A new array, so memoized consumers see the change
    state.generatedImages = [...state.generatedImages, ...newImages];
  }
}

function handleWidgetPacket(
  state: ProcessedMessageState,
  packet: Packet,
  groupKey: string,
): void {
  const { obj, placement } = packet;
  const direct = !isNestedPacket(packet);
  if (obj.type === PacketType.WIDGET_GUIDE_START) {
    if (direct) state.steplessGroupKeys.add(groupKey);
    return;
  }
  const delta =
    obj.type === PacketType.TOOL_CALL_ARGUMENT_DELTA &&
    obj.tool_type === SHOW_WIDGET_TOOL_TYPE;
  const start = obj.type === PacketType.SHOW_WIDGET_START;
  if (
    !start &&
    !delta &&
    obj.type !== PacketType.SECTION_END &&
    obj.type !== PacketType.ERROR &&
    obj.type !== PacketType.CUSTOM_TOOL_START
  )
    return;

  const key = direct ? groupKey : `${groupKey}-${placement.sub_turn_index}`;
  const current = state.widgets.get(key);
  if (start || delta) {
    if (direct) state.steplessGroupKeys.add(groupKey);
    state.widgets.set(
      key,
      start
        ? {
            turnIndex: placement.turn_index,
            title: obj.title,
            code: obj.widget_code,
            status: obj.complete ? "complete" : "stopped",
          }
        : {
            turnIndex: placement.turn_index,
            title:
              (current?.title ?? "") + String(obj.argument_deltas.title ?? ""),
            code:
              (current?.code ?? "") +
              String(obj.argument_deltas.widget_code ?? ""),
            status: "streaming",
          },
    );
  } else if (current) {
    if (obj.type === PacketType.CUSTOM_TOOL_START) {
      // A refused call belongs back on the timeline.
      state.widgets.delete(key);
      if (direct) state.steplessGroupKeys.delete(groupKey);
    } else if (obj.type === PacketType.ERROR) {
      current.status = "failed";
    } else if (current.status === "streaming") {
      current.status = "stopped";
    }
  }
}

function handleStreamingStatusPacket(
  state: ProcessedMessageState,
  packet: Packet,
): void {
  if (isNestedPacket(packet)) return;

  if (FINAL_ANSWER_PACKET_TYPES_SET.has(packet.obj.type as PacketType)) {
    state.finalAnswerComing = true;
  }

  if (packet.obj.type === PacketType.MESSAGE_START) {
    const messageStart = packet.obj as MessageStart;
    if (messageStart.pre_answer_processing_seconds !== undefined) {
      state.toolProcessingDuration = messageStart.pre_answer_processing_seconds;
    }
  }
}

// A stop that waits for approval pauses the response; it does not end it.
function handleStopPacket(state: ProcessedMessageState, packet: Packet): void {
  if (
    packet.obj.type !== PacketType.STOP ||
    packet.obj.stop_reason === StopReason.AWAITING_USER ||
    state.stopPacketSeen
  ) {
    return;
  }

  for (const widget of state.widgets.values()) {
    if (widget.status === "streaming") widget.status = "stopped";
  }
  state.stopPacketSeen = true;
  state.isComplete = true;
  state.stopReason = (packet.obj as Stop).stop_reason;
  // Nothing follows Stop, so the latest text is the answer, even when its step also called a tool.
  if (state.displayGroupKeys.size > 0) {
    state.finalAnswerComing = true;
  }

  // Close every still-open group — this is why the final-answer group gets its SECTION_END (the
  // backend never sends one).
  state.seenGroupKeys.forEach((groupKey) => {
    if (!state.groupKeysWithSectionEnd.has(groupKey)) {
      injectSectionEnd(state, groupKey);
    }
  });

  // Nothing follows Stop, so each open nested call ends with the response.
  state.nestedCallsMap.forEach((calls) =>
    calls.forEach((call) => {
      if (!call.some(isGroupEndPacket)) {
        call.push({
          placement: call[0]!.placement,
          obj: { type: PacketType.SECTION_END },
        });
      }
    }),
  );
}

// The model can write a message and then call a tool, so the answer is not final yet. Every tool
// packet up to the tool's start is part of a new call, even when the call's arguments streamed
// before the message. Packets after the start (such as a code mode cell's closing record) are not.
// Reasoning is not a tool call.
function handleToolAfterMessagePacket(
  state: ProcessedMessageState,
  packet: Packet,
  groupKey: string,
): void {
  if (!isActualToolCallPacket(packet)) return;
  if (
    state.finalAnswerComing &&
    !state.stopPacketSeen &&
    !state.startedToolGroupKeys.has(groupKey)
  ) {
    state.finalAnswerComing = false;
  }
  if (packet.obj.type !== PacketType.TOOL_CALL_ARGUMENT_DELTA) {
    state.startedToolGroupKeys.add(groupKey);
  }
}

function addPacketToGroup(
  state: ProcessedMessageState,
  packet: Packet,
  groupKey: string,
): void {
  const existingGroup = state.groupedPacketsMap.get(groupKey);
  if (existingGroup) {
    existingGroup.push(packet);
  } else {
    state.groupedPacketsMap.set(groupKey, [packet]);
  }

  const subTurnIndex = packet.placement.sub_turn_index;
  if (subTurnIndex === undefined || subTurnIndex === null) return;
  const calls =
    state.nestedCallsMap.get(groupKey) ?? new Map<number, Packet[]>();
  state.nestedCallsMap.set(groupKey, calls);
  const call = calls.get(subTurnIndex) ?? [];
  // Placed at parent level, so the tool's own renderer reads it as a direct call.
  call.push({
    ...packet,
    placement: { ...packet.placement, sub_turn_index: null },
  });
  calls.set(subTurnIndex, call);
}

function processPacket(state: ProcessedMessageState, packet: Packet): void {
  if (!packet) return;

  // Older servers still send this; it must not become the first packet of a group.
  if (packet.obj.type === PacketType.TOP_LEVEL_BRANCHING) return;

  handleTurnTransition(state, packet);

  const groupKey = getGroupKey(packet);
  state.seenGroupKeys.add(groupKey);

  if (isGroupEndPacket(packet)) {
    state.groupKeysWithSectionEnd.add(groupKey);
  }

  addPacketToGroup(state, packet, groupKey);

  if (isCodeModePacket(packet)) {
    const program = state.codeModePrograms.get(groupKey) ?? {
      cellId: null,
      running: false,
    };
    state.codeModePrograms.set(groupKey, nextCodeModeProgram(program, packet));
  }

  // Debug and control packets can precede the first rendered packet.
  if (
    !state.toolGroupKeys.has(groupKey) &&
    !state.displayGroupKeys.has(groupKey)
  ) {
    if (isToolPacket(packet, false)) {
      state.toolGroupKeys.add(groupKey);
    }
    if (isDisplayPacket(packet)) {
      state.displayGroupKeys.add(groupKey);
    }
  }

  handleImagePacket(state, packet);
  handleWidgetPacket(state, packet, groupKey);

  if (packet.obj.type === PacketType.MESSAGE_END) {
    state.isComplete = true;
  }

  handleCitationPacket(state, packet);
  handleDocumentPacket(state, packet);
  handleStreamingStatusPacket(state, packet);
  handleStopPacket(state, packet);
  handleToolAfterMessagePacket(state, packet, groupKey);
}

export function processPackets(
  state: ProcessedMessageState,
  rawPackets: Packet[],
): ProcessedMessageState {
  // A shorter or replaced list (regenerate, replay, history reload) rebuilds, so a re-streamed
  // turn is never double-counted and a dropped packet never lingers.
  if (
    state.nextPacketIndex > rawPackets.length ||
    (state.nextPacketIndex > 0 &&
      rawPackets[state.nextPacketIndex - 1] !== state.lastPacket)
  ) {
    state = createInitialState(state.nodeId);
  }

  const prevProcessedIndex = state.nextPacketIndex;

  for (let i = state.nextPacketIndex; i < rawPackets.length; i++) {
    const packet = rawPackets[i];
    if (packet) {
      processPacket(state, packet);
    }
  }

  state.nextPacketIndex = rawPackets.length;
  state.lastPacket = rawPackets.at(-1) ?? null;

  // Rebuild only when new packets arrived, to preserve array identity for memoized consumers.
  if (prevProcessedIndex !== rawPackets.length) {
    state.toolGroups = buildGroupsFromKeys(state, state.toolGroupKeys);
    state.potentialDisplayGroups = buildGroupsFromKeys(
      state,
      state.displayGroupKeys,
    );
  }

  return state;
}

// Keep each group's own packets in a new array ref (change detection); keep only content groups;
// sort by turn then tab.
function buildGroupsFromKeys(
  state: ProcessedMessageState,
  keys: Set<string>,
): GroupedPacket[] {
  return Array.from(keys)
    .filter((key) => !state.steplessGroupKeys.has(key))
    .map((key) => {
      const { turn_index, tab_index } = parseToolKey(key);
      const packets = state.groupedPacketsMap.get(key);
      if (!packets) return null;
      const nestedCalls = nestedCallSnapshot(
        state.nestedCallsMap.get(key) ?? new Map<number, Packet[]>(),
      );
      return {
        turn_index,
        tab_index,
        packets: packets.filter((packet) => !isNestedPacket(packet)),
        nestedCalls,
        codeMode: state.codeModePrograms.get(key) ?? null,
      };
    })
    .filter(
      (g): g is GroupedPacket => g !== null && hasContentPackets(g.packets),
    )
    .sort((a, b) => {
      if (a.turn_index !== b.turn_index) {
        return a.turn_index - b.turn_index;
      }
      return a.tab_index - b.tab_index;
    });
}
