import type { CitationInfo } from "@onyx-ai/shared/api";
import {
  Packet,
  PacketType,
  StreamingCitation,
  StopReason,
  SearchToolDocumentsDelta,
  FetchToolDocuments,
  PostgresToolDocuments,
  GeneratedImage,
  MessageStart,
  PublishedFile,
  ToolCallArgumentDelta,
  isCodeInterpreterToolType,
  IMAGE_GENERATION_TOOL_TYPE,
  SHOW_WIDGET_TOOL_TYPE,
} from "@/app/app/services/streamingModels";
import { CitationMap } from "@/app/app/types";
import { hostedPageResult } from "@/lib/hostedPages/stream";
import { OnyxDocument } from "@/lib/search/types";
import {
  isActualToolCallPacket,
  isToolPacket,
  isDisplayPacket,
} from "@/app/app/services/packetUtils";
import {
  getToolKey,
  parseToolKey,
} from "@/lib/timeline/chat/message/messageComponents/toolDisplayHelpers";
import {
  CodeModeProgram,
  isCodeModePacket,
  isGroupEndPacket,
  isNestedPacket,
  NestedCall,
  nestedCallSnapshot,
  nextCodeModeProgram,
} from "@/lib/timeline/chat/packetHelpers";

export { parseToolKey };

/** The call that made an output. */
export interface OutputPlacement {
  turnIndex: number;
  /** The parallel call (tab) of the turn that made it. */
  tabIndex: number;
  /** The call of a code mode program that made it; null for a direct call. */
  subTurnIndex: number | null;
}

export interface PlacedImage extends GeneratedImage, OutputPlacement {
  kind: "image";
}

/**
 * `streaming` while the model writes the code; `complete` once the call's
 * arguments are complete; `stopped` when the run stopped during the call;
 * `failed` when the call ended with an error.
 */
export type WidgetState = "streaming" | "complete" | "stopped" | "failed";

export interface PlacedWidget extends OutputPlacement {
  kind: "widget";
  title: string;
  /** The code so far while it streams; the whole code once complete. */
  code: string;
  state: WidgetState;
}

/** What a call shows in the answer, right after its step. */
export type PlacedOutput = PlacedImage | PlacedWidget;

export interface PlacedPublishedFile extends PublishedFile {
  turnIndex: number;
}

export interface ProcessorState {
  nodeId: number;
  nextPacketIndex: number;
  acceptedPacketCount: number;

  citations: StreamingCitation[];
  seenCitationDocIds: Set<string>;
  citationMap: CitationMap;

  documentMap: Map<string, OnyxDocument>;

  groupedPacketsMap: Map<string, Packet[]>;
  nestedCallsMap: Map<string, Map<number, Packet[]>>;
  // The last nested-call list built for each group; unchanged calls keep their
  // objects across batches
  nestedCallSnapshots: Map<string, NestedCall[]>;
  seenGroupKeys: Set<string>;
  groupKeysWithSectionEnd: Set<string>;
  startedToolGroupKeys: Set<string>;
  codeModePrograms: Map<string, CodeModeProgram>;

  toolGroupKeys: Set<string>;
  displayGroupKeys: Set<string>;

  // Images from every image generation call, nested calls included, unique
  // by file_id, and one visual per show_widget call, in arrival order
  placedOutputs: PlacedOutput[];
  // The groups that show no timeline step: direct show_widget calls, whose
  // visual shows in the answer, and the visuals guide, a silent setup call.
  steplessGroupKeys: Set<string>;

  // Files from every publishing call, nested calls included, in arrival
  // order and unique by file_id
  publishedFiles: PlacedPublishedFile[];

  // The skills that each skill file tool call saved, nested calls included,
  // in arrival order. A skill saved twice is listed twice.
  savedSkillIds: string[];

  // The artifacts that the agent's calls hosted as pages, in arrival order.
  hostedPageIds: string[];

  finalAnswerComing: boolean;
  stopPacketSeen: boolean;
  stopReason: StopReason | undefined;
  // The response summarized the chat's older messages while it ran.
  contextCompacted: boolean;

  toolProcessingDuration: number | undefined;

  toolGroups: GroupedPacket[];
  potentialDisplayGroups: GroupedPacket[];
}

export interface GroupedPacket {
  turn_index: number;
  tab_index: number;
  /** The group's own packets, without the packets of nested calls. Step kind,
   * renderer, header, and end read only these. */
  packets: Packet[];
  /** The tool calls nested under this group, ordered by sub_turn_index. */
  nestedCalls: NestedCall[];
  /** Every packet of the group, nested calls included, in stream order. */
  streamPackets: Packet[];
  /** The program of a code mode group; null for other groups. */
  codeMode: CodeModeProgram | null;
}

export function createInitialState(nodeId: number): ProcessorState {
  return {
    nodeId,
    nextPacketIndex: 0,
    acceptedPacketCount: 0,
    citations: [],
    seenCitationDocIds: new Set(),
    citationMap: {},
    documentMap: new Map(),
    groupedPacketsMap: new Map(),
    nestedCallsMap: new Map(),
    nestedCallSnapshots: new Map(),
    seenGroupKeys: new Set(),
    groupKeysWithSectionEnd: new Set(),
    startedToolGroupKeys: new Set(),
    codeModePrograms: new Map(),
    toolGroupKeys: new Set(),
    displayGroupKeys: new Set(),
    placedOutputs: [],
    steplessGroupKeys: new Set(),
    publishedFiles: [],
    savedSkillIds: [],
    hostedPageIds: [],
    finalAnswerComing: false,
    stopPacketSeen: false,
    stopReason: undefined,
    contextCompacted: false,
    toolProcessingDuration: undefined,
    toolGroups: [],
    potentialDisplayGroups: [],
  };
}

function injectSectionEnd(state: ProcessorState, groupKey: string): void {
  if (state.groupKeysWithSectionEnd.has(groupKey)) {
    return; // Already has SECTION_END
  }

  const { turn_index, tab_index } = parseToolKey(groupKey);

  const syntheticPacket: Packet = {
    placement: { turn_index, tab_index },
    obj: { type: PacketType.SECTION_END, synthetic: true },
  };

  const existingGroup = state.groupedPacketsMap.get(groupKey);
  if (existingGroup) {
    existingGroup.push(syntheticPacket);
  }
  state.groupKeysWithSectionEnd.add(groupKey);
}

/**
 * Content packet types that indicate a group has meaningful content to display
 */
const CONTENT_PACKET_TYPES_SET = new Set<PacketType>([
  PacketType.USER_MESSAGE,
  PacketType.MESSAGE_START,
  PacketType.SEARCH_TOOL_START,
  PacketType.IMAGE_GENERATION_TOOL_START,
  PacketType.PYTHON_TOOL_START,
  PacketType.TOOL_CALL_ARGUMENT_DELTA,
  PacketType.CUSTOM_TOOL_START,
  PacketType.FILE_READER_START,
  PacketType.FETCH_TOOL_START,
  PacketType.MEMORY_TOOL_START,
  PacketType.MEMORY_TOOL_NO_ACCESS,
  PacketType.POSTGRES_TOOL_START,
  PacketType.REASONING_START,
  PacketType.DEEP_RESEARCH_PLAN_START,
  PacketType.RESEARCH_AGENT_START,
  PacketType.EXEC_COMMAND_START,
  PacketType.WRITE_STDIN_START,
  PacketType.FILE_TOOL_PROGRESS,
  PacketType.APPLY_PATCH_START,
  PacketType.PUBLISH_FILES_START,
  PacketType.TOOL_QUESTION_REQUEST,
  PacketType.WIDGET_GUIDE_START,
  PacketType.SHOW_WIDGET_START,
  PacketType.INTEGRATION_CONNECTED,
]);

// Packets that open a call before its start packet: the pre-start rule in
// .agents/feature-map/components/streaming-protocol.md.
const PRE_START_PACKET_TYPES = new Set<PacketType>([
  PacketType.TOOL_CALL_ARGUMENT_DELTA,
  PacketType.FILE_TOOL_PROGRESS,
]);

function hasContentPackets(packets: Packet[]): boolean {
  return packets.some((packet) => {
    if (isCodeModePacket(packet)) return true;
    const type = packet.obj.type as PacketType;
    if (type === PacketType.TOOL_CALL_ARGUMENT_DELTA) {
      const toolType = (packet.obj as ToolCallArgumentDelta).tool_type;
      return (
        isCodeInterpreterToolType(toolType) ||
        toolType === IMAGE_GENERATION_TOOL_TYPE ||
        toolType === SHOW_WIDGET_TOOL_TYPE
      );
    }
    return CONTENT_PACKET_TYPES_SET.has(type);
  });
}

/**
 * Packet types that indicate final answer content is coming
 */
const FINAL_ANSWER_PACKET_TYPES_SET = new Set<PacketType>([
  PacketType.MESSAGE_START,
  PacketType.MESSAGE_DELTA,
]);

function handleTurnTransition(state: ProcessorState, packet: Packet): void {
  const currentTurnIndex = packet.placement.turn_index;

  const previousTurnIndices = new Set(
    Array.from(state.seenGroupKeys).map((key) => parseToolKey(key).turn_index)
  );

  const isNewTurnIndex = !previousTurnIndices.has(currentTurnIndex);

  // If we see a new turn_index (not just tab_index), inject SECTION_END for previous groups
  if (isNewTurnIndex && state.seenGroupKeys.size > 0) {
    state.seenGroupKeys.forEach((prevGroupKey) => {
      // A call that has only streamed its arguments has not started yet; its
      // start and end come after the provider stream ends.
      const notStarted =
        !state.startedToolGroupKeys.has(prevGroupKey) &&
        (state.groupedPacketsMap.get(prevGroupKey) ?? []).every((p) =>
          PRE_START_PACKET_TYPES.has(p.obj.type as PacketType)
        );
      if (!state.groupKeysWithSectionEnd.has(prevGroupKey) && !notStarted) {
        injectSectionEnd(state, prevGroupKey);
      }
    });
  }
}

function handleCitationPacket(state: ProcessorState, packet: Packet): void {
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

function handleDocumentPacket(state: ProcessorState, packet: Packet): void {
  if (packet.obj.type === PacketType.MESSAGE_START) {
    // An answer can cite documents that no step of this response found, such
    // as those in an agent's result. They arrive only with the answer.
    for (const doc of (packet.obj as MessageStart).final_documents ?? []) {
      if (doc.document_id && !state.documentMap.has(doc.document_id)) {
        state.documentMap.set(doc.document_id, doc);
      }
    }
  } else if (packet.obj.type === PacketType.SEARCH_TOOL_DOCUMENTS_DELTA) {
    const docDelta = packet.obj as SearchToolDocumentsDelta;
    if (docDelta.documents) {
      for (const doc of docDelta.documents) {
        if (doc.document_id) {
          state.documentMap.set(doc.document_id, doc);
        }
      }
    }
  } else if (packet.obj.type === PacketType.FETCH_TOOL_DOCUMENTS) {
    const fetchDocuments = packet.obj as FetchToolDocuments;
    if (fetchDocuments.documents) {
      for (const doc of fetchDocuments.documents) {
        if (doc.document_id) {
          state.documentMap.set(doc.document_id, doc);
        }
      }
    }
  } else if (packet.obj.type === PacketType.POSTGRES_TOOL_DOCUMENTS) {
    const postgresDocuments = packet.obj as PostgresToolDocuments;
    for (const doc of postgresDocuments.documents) {
      if (doc.document_id) {
        state.documentMap.set(doc.document_id, doc);
      }
    }
  }
}

function handleOutputPacket(state: ProcessorState, packet: Packet): void {
  const { obj, placement } = packet;
  const isWidgetDelta =
    obj.type === PacketType.TOOL_CALL_ARGUMENT_DELTA &&
    obj.tool_type === SHOW_WIDGET_TOOL_TYPE;
  if (
    obj.type !== PacketType.IMAGE_GENERATION_TOOL_DELTA &&
    obj.type !== PacketType.STOP &&
    obj.type !== PacketType.SHOW_WIDGET_START &&
    obj.type !== PacketType.CUSTOM_TOOL_START &&
    obj.type !== PacketType.ERROR &&
    obj.type !== PacketType.SECTION_END &&
    !isWidgetDelta
  )
    return;
  const at: OutputPlacement = {
    turnIndex: placement.turn_index,
    tabIndex: placement.tab_index ?? 0,
    subTurnIndex: placement.sub_turn_index ?? null,
  };
  if (obj.type === PacketType.IMAGE_GENERATION_TOOL_DELTA) {
    const seenFileIds = new Set(
      state.placedOutputs.flatMap((output) =>
        output.kind === "image" ? [output.file_id] : []
      )
    );
    const newImages: PlacedImage[] = [];
    for (const image of obj.images) {
      if (seenFileIds.has(image.file_id)) continue;
      seenFileIds.add(image.file_id);
      newImages.push({ ...image, ...at, kind: "image" });
    }
    if (newImages.length > 0) {
      // A new array, so memoized consumers see the change
      state.placedOutputs = [...state.placedOutputs, ...newImages];
    }
    return;
  }

  // A run that stops ends every visual that is still being written.
  if (obj.type === PacketType.STOP) {
    if (obj.stop_reason === StopReason.AWAITING_USER) return;
    if (
      state.placedOutputs.some(
        (output) => output.kind === "widget" && output.state === "streaming"
      )
    ) {
      state.placedOutputs = state.placedOutputs.map((output) =>
        output.kind === "widget" && output.state === "streaming"
          ? { ...output, state: "stopped" }
          : output
      );
    }
    return;
  }

  const index = state.placedOutputs.findIndex(
    (output) =>
      output.kind === "widget" &&
      output.turnIndex === at.turnIndex &&
      output.tabIndex === at.tabIndex &&
      output.subTurnIndex === at.subTurnIndex
  );
  const current = state.placedOutputs[index];
  // The server refused the call and shows it as a generic tool step, as on
  // replay: the step returns and the visual goes.
  if (obj.type === PacketType.CUSTOM_TOOL_START) {
    if (current?.kind !== "widget") return;
    state.placedOutputs = state.placedOutputs.filter((_, i) => i !== index);
    const groupKeys = new Set(state.steplessGroupKeys);
    groupKeys.delete(getToolKey(at.turnIndex, at.tabIndex));
    state.steplessGroupKeys = groupKeys;
    return;
  }
  const widget: PlacedWidget =
    current?.kind === "widget"
      ? current
      : { ...at, kind: "widget", title: "", code: "", state: "streaming" };
  let next: PlacedWidget;
  if (isWidgetDelta) {
    next = {
      ...widget,
      title: widget.title + String(obj.argument_deltas.title ?? ""),
      code: widget.code + String(obj.argument_deltas.widget_code ?? ""),
    };
  } else if (obj.type === PacketType.SHOW_WIDGET_START) {
    next = {
      ...widget,
      title: obj.title,
      code: obj.widget_code,
      state: obj.complete ? "complete" : "stopped",
    };
  } else if (current && obj.type === PacketType.ERROR) {
    next = { ...widget, state: "failed" };
  } else if (
    current &&
    obj.type === PacketType.SECTION_END &&
    widget.state === "streaming"
  ) {
    // The call ended before its arguments were complete.
    next = { ...widget, state: "stopped" };
  } else {
    return;
  }
  if (index === -1 && at.subTurnIndex === null) {
    state.steplessGroupKeys = new Set(state.steplessGroupKeys).add(
      getToolKey(at.turnIndex, at.tabIndex)
    );
  }
  // A new array, so memoized consumers see the change
  state.placedOutputs =
    index === -1
      ? [...state.placedOutputs, next]
      : state.placedOutputs.map((output, i) => (i === index ? next : output));
}

function handlePublishedFilesPacket(
  state: ProcessorState,
  packet: Packet
): void {
  if (packet.obj.type !== PacketType.PUBLISH_FILES_END) {
    return;
  }
  const seenFileIds = new Set(state.publishedFiles.map((f) => f.file_id));
  const newFiles: PlacedPublishedFile[] = [];
  for (const file of packet.obj.files) {
    if (seenFileIds.has(file.file_id)) continue;
    seenFileIds.add(file.file_id);
    newFiles.push({ ...file, turnIndex: packet.placement.turn_index });
  }
  if (newFiles.length > 0) {
    // A new array, so memoized consumers see the change
    state.publishedFiles = [...state.publishedFiles, ...newFiles];
  }
}

function handleSavedSkillsPacket(state: ProcessorState, packet: Packet): void {
  if (packet.obj.type !== PacketType.APPLY_PATCH_END || packet.obj.error) {
    return;
  }
  const saved = (packet.obj.skills ?? [])
    .filter((skill) => skill.changed)
    .map((skill) => skill.id);
  if (saved.length > 0) {
    // A new array, so memoized consumers see the change
    state.savedSkillIds = [...state.savedSkillIds, ...saved];
  }
}

function handleHostedPagePacket(state: ProcessorState, packet: Packet): void {
  const hosted = hostedPageResult(packet.obj);
  if (hosted) {
    // A new array, so memoized consumers see the change
    state.hostedPageIds = [...state.hostedPageIds, hosted.artifactId];
  }
}

function handleStreamingStatusPacket(
  state: ProcessorState,
  packet: Packet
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

function handleStopPacket(state: ProcessorState, packet: Packet): void {
  // An approval wait pauses the response: it continues after the decisions.
  if (
    packet.obj.type !== PacketType.STOP ||
    packet.obj.stop_reason === StopReason.AWAITING_USER ||
    state.stopPacketSeen
  ) {
    return;
  }

  state.stopPacketSeen = true;
  state.stopReason = packet.obj.stop_reason;

  // Nothing follows Stop, so the latest text is the answer, even when its
  // step also called a tool.
  const latestDisplayKey = Array.from(state.displayGroupKeys).at(-1);
  if (
    latestDisplayKey !== undefined &&
    !state.groupedPacketsMap
      .get(latestDisplayKey)
      ?.some((p) => p.obj.type === PacketType.USER_MESSAGE)
  ) {
    state.finalAnswerComing = true;
  }

  // Inject SECTION_END for all group keys that don't have one
  state.seenGroupKeys.forEach((groupKey) => {
    if (!state.groupKeysWithSectionEnd.has(groupKey)) {
      injectSectionEnd(state, groupKey);
    }
  });

  // Nothing follows Stop, so each open nested call ends with the response.
  state.nestedCallsMap.forEach(endOpenNestedCalls);
}

function endOpenNestedCalls(calls: Map<number, Packet[]>): void {
  calls.forEach((call) => {
    if (!call.some(isGroupEndPacket)) {
      call.push({
        placement: call[0]!.placement,
        obj: { type: PacketType.SECTION_END, synthetic: true },
      });
    }
  });
}

function handleToolAfterMessagePacket(
  state: ProcessorState,
  packet: Packet,
  groupKey: string
): void {
  // The model can write a message and then call a tool, so the answer is not
  // final yet. Every tool packet up to the tool's start is part of a new call,
  // even when the call's arguments streamed before the message. Packets after
  // the start (such as a code mode cell's closing record) are not. Reasoning is
  // not a tool call.
  if (!isActualToolCallPacket(packet)) return;
  if (
    state.finalAnswerComing &&
    !state.stopPacketSeen &&
    !state.startedToolGroupKeys.has(groupKey)
  ) {
    state.finalAnswerComing = false;
  }
  if (!PRE_START_PACKET_TYPES.has(packet.obj.type as PacketType)) {
    state.startedToolGroupKeys.add(groupKey);
  }
}

function addPacketToGroup(
  state: ProcessorState,
  packet: Packet,
  groupKey: string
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
  // Placed at parent level, so the tool's own renderer reads it as a direct call
  call.push({
    ...packet,
    placement: { ...packet.placement, sub_turn_index: null },
  });
  calls.set(subTurnIndex, call);
}

function processPacket(state: ProcessorState, packet: Packet): void {
  if (!packet) return;

  // A compaction is no step and no text: it must not open a group or end the
  // groups before it.
  if (packet.obj.type === PacketType.CONTEXT_COMPACTION) {
    state.contextCompacted = true;
    return;
  }

  // Handle turn transitions (inject SECTION_END for previous groups)
  handleTurnTransition(state, packet);

  const groupKey = getToolKey(
    packet.placement.turn_index,
    packet.placement.tab_index
  );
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
    if (
      packet.obj.type === PacketType.CODE_MODE_DELTA &&
      packet.obj.status != null &&
      packet.obj.status !== "running"
    ) {
      endOpenNestedCalls(state.nestedCallsMap.get(groupKey) ?? new Map());
    }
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

  if (packet.obj.type === PacketType.WIDGET_GUIDE_START) {
    state.steplessGroupKeys = new Set(state.steplessGroupKeys).add(groupKey);
  }
  handleOutputPacket(state, packet);
  handlePublishedFilesPacket(state, packet);
  handleSavedSkillsPacket(state, packet);
  handleHostedPagePacket(state, packet);
  handleCitationPacket(state, packet);
  handleDocumentPacket(state, packet);
  handleStreamingStatusPacket(state, packet);
  handleStopPacket(state, packet);
  handleToolAfterMessagePacket(state, packet, groupKey);
}

export function processPackets(
  state: ProcessorState,
  rawPackets: Packet[]
): ProcessorState {
  // Handle reset (packets array shrunk - upstream replaced with shorter list)
  if (state.nextPacketIndex > rawPackets.length) {
    state = createInitialState(state.nodeId);
  }

  const prevProcessedIndex = state.nextPacketIndex;

  // Process only new packets
  for (let i = state.nextPacketIndex; i < rawPackets.length; i++) {
    const packet = rawPackets[i];
    if (packet) {
      processPacket(state, packet);
      if (packet.obj.type === PacketType.USER_MESSAGE)
        state.acceptedPacketCount = i + 1;
    }
  }

  state.nextPacketIndex = rawPackets.length;

  // Only rebuild result arrays if we processed new packets
  // This prevents creating new references when nothing changed
  if (prevProcessedIndex !== rawPackets.length) {
    // Build result arrays after processing new packets
    state.toolGroups = buildGroupsFromKeys(state, state.toolGroupKeys);
    state.potentialDisplayGroups = buildGroupsFromKeys(
      state,
      state.displayGroupKeys
    );
  }

  return state;
}

/**
 * Build GroupedPacket array from a set of group keys.
 * Filters to only include groups with meaningful content and sorts by turn/tab index.
 *
 * @example
 * // Input: state.groupedPacketsMap + keys Set
 * // ┌─────────────────────────────────────────────────────┐
 * // │ groupedPacketsMap = {                               │
 * // │   "0-0" → [packet1, packet2]                       │
 * // │   "0-1" → [packet3]                                │
 * // │   "1-0" → [packet4, packet5]                       │
 * // │   "2-0" → [empty_packet]  ← no content packets     │
 * // │ }                                                  │
 * // │ keys = Set{"0-0", "0-1", "1-0", "2-0"}             │
 * // └─────────────────────────────────────────────────────┘
 * //
 * // Step 1: Map keys → GroupedPacket (parse key, split parent packets from nested calls)
 * // ┌─────────────────────────────────────────────────────┐
 * // │ "0-0" → { turn_index:0, tab_index:0, packets:[...] }│
 * // │ "0-1" → { turn_index:0, tab_index:1, packets:[...] }│
 * // │ "1-0" → { turn_index:1, tab_index:0, packets:[...] }│
 * // │ "2-0" → { turn_index:2, tab_index:0, packets:[...] }│
 * // └─────────────────────────────────────────────────────┘
 * //
 * // Step 2: Filter (hasContentPackets check)
 * // ┌─────────────────────────────────────────────────────┐
 * // │ ✓ "0-0" has MESSAGE_START        → keep            │
 * // │ ✓ "0-1" has SEARCH_TOOL_START    → keep            │
 * // │ ✓ "1-0" has PYTHON_TOOL_START    → keep            │
 * // │ ✗ "2-0" no content packets       → filtered out    │
 * // └─────────────────────────────────────────────────────┘
 * //
 * // Step 3: Sort by turn_index, then tab_index
 * // ┌─────────────────────────────────────────────────────┐
 * // │ Output: GroupedPacket[]                             │
 * // ├─────────────────────────────────────────────────────┤
 * // │ [0] turn_index=0, tab_index=0, packets=[...]       │
 * // │ [1] turn_index=0, tab_index=1, packets=[...]       │
 * // │ [2] turn_index=1, tab_index=0, packets=[...]       │
 * // └─────────────────────────────────────────────────────┘
 */
function buildGroupsFromKeys(
  state: ProcessorState,
  keys: Set<string>
): GroupedPacket[] {
  return Array.from(keys)
    .map((key) => {
      const { turn_index, tab_index } = parseToolKey(key);
      const streamPackets = state.groupedPacketsMap.get(key);
      if (!streamPackets) return null;
      const nestedCalls = nestedCallSnapshot(
        state.nestedCallsMap.get(key) ?? new Map<number, Packet[]>(),
        state.nestedCallSnapshots.get(key)
      );
      state.nestedCallSnapshots.set(key, nestedCalls);
      return {
        turn_index,
        tab_index,
        packets: streamPackets.filter((p) => !isNestedPacket(p)),
        nestedCalls,
        streamPackets: [...streamPackets],
        codeMode: state.codeModePrograms.get(key) ?? null,
      };
    })
    .filter(
      (g): g is GroupedPacket => g !== null && hasContentPackets(g.packets)
    )
    .sort((a, b) => {
      if (a.turn_index !== b.turn_index) {
        return a.turn_index - b.turn_index;
      }
      return a.tab_index - b.tab_index;
    });
}
