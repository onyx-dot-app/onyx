/** The agent tools of every tool family, and their calls read from packets. */
import {
  readCustomToolCall,
  PacketType,
  StopReason,
  type Packet,
} from "@/app/app/services/streamingModels";
import {
  isNestedPacket,
  packetsByCall,
} from "@/lib/timeline/chat/packetHelpers";

export interface AgentTool {
  action: "spawn" | "send" | "interrupt" | "wait";
  /** The argument that names the agent, or null when the call names none. */
  nameArg: string | null;
  /** Whether the server turns each `/` of the name into `-` for the
   *  agent's path, as it does for a description. */
  slashesToDashes?: boolean;
  /** The argument that holds the text sent to the agent. */
  messageArg: string | null;
}

/** The agent tools by the name the model calls them. Each tool family spawns
 *  and messages agents with its own names and arguments. */
const AGENT_TOOLS: ReadonlyMap<string, AgentTool> = new Map([
  [
    "spawn_agent",
    { action: "spawn", nameArg: "task_name", messageArg: "message" },
  ],
  [
    "agent",
    {
      action: "spawn",
      nameArg: "description",
      messageArg: "prompt",
      slashesToDashes: true,
    },
  ],
  [
    "send_message",
    { action: "send", nameArg: "target", messageArg: "message" },
  ],
  [
    "interrupt_agent",
    { action: "interrupt", nameArg: "target", messageArg: null },
  ],
  ["wait_agent", { action: "wait", nameArg: null, messageArg: null }],
  ["wait_agents", { action: "wait", nameArg: null, messageArg: null }],
]);

function agentTool(packets: readonly Packet[]): AgentTool | undefined {
  for (const { obj } of packets) {
    if (obj.type === PacketType.CUSTOM_TOOL_START)
      return AGENT_TOOLS.get(obj.tool_name);
  }
  return undefined;
}

export function isAgentToolPacket(packet: Packet): boolean {
  return agentTool([packet]) !== undefined;
}

/** A spawn call's first packet: consecutive spawns of a turn form a group. */
export function isSpawnPacket(packet: Packet): boolean {
  return agentTool([packet])?.action === "spawn";
}

function stringArg(args: Record<string, unknown>, key: string): string {
  const value = args[key];
  return typeof value === "string" ? value.trim() : "";
}

/** One agent tool call, read from its packets. */
export interface AgentToolCall {
  action: AgentTool["action"];
  name: string;
  /** The last part of the spawned agent's path. */
  agentName: string;
  message: string;
  failed: boolean;
  isComplete: boolean;
}

/** Each agent tool call in the packets, by its turn and tab, in stream order. */
export function agentToolCalls(packets: readonly Packet[]): AgentToolCall[] {
  return packetsByCall(packets).flatMap((tabPackets) => {
    const tool = agentTool(tabPackets);
    if (!tool) return [];
    const { args, failed, isComplete } = readCustomToolCall(tabPackets);
    const name =
      args && tool.nameArg
        ? stringArg(args, tool.nameArg) ||
          (tool.action === "send" ? stringArg(args, "to") : "")
        : "";
    const call: AgentToolCall = {
      action: tool.action,
      name,
      agentName: tool.slashesToDashes ? name.replaceAll("/", "-") : name,
      message: args && tool.messageArg ? stringArg(args, tool.messageArg) : "",
      failed,
      isComplete,
    };
    return [call];
  });
}

/** A successful wait can end a response before the agents return their
 * results. A wait followed by more output did not end the response. */
export function terminalAgentWait(packets: readonly Packet[]) {
  const stop = packets.at(-1)?.obj;
  if (
    stop?.type !== PacketType.STOP ||
    (stop.stop_reason && stop.stop_reason !== StopReason.FINISHED)
  )
    return null;

  const start = packets.findLast(
    (packet) =>
      !isNestedPacket(packet) && agentTool([packet])?.action === "wait"
  );
  if (!start) return null;
  const { turn_index, tab_index } = start.placement;
  const call: Packet[] = [];
  for (const packet of packets) {
    if (isNestedPacket(packet) || packet.obj.type === PacketType.STOP) continue;
    if (packet.placement.turn_index > turn_index) return null;
    if (
      packet.placement.turn_index === turn_index &&
      (packet.placement.tab_index ?? 0) === (tab_index ?? 0)
    )
      call.push(packet);
  }
  const { args, failed, isComplete } = readCustomToolCall(call);
  if (
    failed ||
    !isComplete ||
    call.some(({ obj }) => obj.type === PacketType.SECTION_END && obj.synthetic)
  )
    return null;
  const targets = Array.isArray(args?.targets) ? args.targets : [];
  const spawned = agentToolCalls(packets).filter(
    (call) => call.action === "spawn" && !call.failed
  );
  return {
    start,
    targets: new Set(
      targets.filter((item): item is string => typeof item === "string")
    ),
    spawned: new Set(spawned.map((call) => `/root/${call.agentName}`)),
    research: packets.some(
      ({ obj }) =>
        obj.type === PacketType.CUSTOM_TOOL_ARGS &&
        (obj.tool_args.agent_type ?? obj.tool_args.subagent_type) ===
          "onyx:deep-research:researcher"
    ),
  };
}
