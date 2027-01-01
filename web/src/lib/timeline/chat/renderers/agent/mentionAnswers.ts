/** The answers of the agents that a question names with `@`, read from the
 * root response's packets. The server starts each named agent with a call of
 * `ask_mentioned_agent` at the response's first step; the agent's own packets
 * nest under that call. */
import {
  isFailedCustomToolDelta,
  PacketType,
  readCustomToolCall,
  type Packet,
} from "@/app/app/services/streamingModels";
import { getTextContent } from "@/app/app/services/packetUtils";
import { removeThinkingTokens } from "@/app/app/services/thinkingTokens";
import type { AnswerAgent, MinimalAgent } from "@/lib/agents/types";
import type { MessageMention } from "@/lib/chat/types";
import {
  isNestedPacket,
  type NestedCall,
} from "@/lib/timeline/chat/packetHelpers";

/** Mirrors `ASK_MENTIONED_AGENT_TOOL_NAME` in `backend/onyx/tools/constants.py`. */
export const ASK_MENTIONED_AGENT_TOOL_NAME = "ask_mentioned_agent";

/** Whether the packet starts the call that runs a named agent. */
export function isMentionCallPacket(packet: Packet): boolean {
  return (
    !isNestedPacket(packet) &&
    packet.obj.type === PacketType.CUSTOM_TOOL_START &&
    packet.obj.tool_name === ASK_MENTIONED_AGENT_TOOL_NAME
  );
}

/** Whether a group of packets is the call that runs a named agent. */
export function isMentionCallGroup(group: {
  packets: readonly Packet[];
}): boolean {
  return group.packets.some(isMentionCallPacket);
}

/** One named agent's answer. */
export interface MentionAnswer {
  /** The agent's id, or null before the call's arguments arrive. */
  agentId: number | null;
  /** The agent's text steps, in order. */
  textCalls: NestedCall[];
  /** The agent did not finish its answer. */
  failed: boolean;
  /** The call has the agent's result. A call that a stop or a time limit
   * closes has none. */
  answered: boolean;
  complete: boolean;
}

function isTextCall(call: NestedCall): boolean {
  return call.packets.some(
    ({ obj }) =>
      obj.type === PacketType.MESSAGE_START ||
      obj.type === PacketType.MESSAGE_DELTA
  );
}

/** Whether a call's own packets hold the agent's result. */
function hasResult(packets: readonly Packet[]): boolean {
  return packets.some(
    ({ obj }) =>
      obj.type === PacketType.CUSTOM_TOOL_DELTA && !isFailedCustomToolDelta(obj)
  );
}

/** The answer that a call's packets hold. `packets` are the call's own
 * packets; `nestedCalls` are the agent's steps. */
export function readMentionAnswer(group: {
  packets: readonly Packet[];
  nestedCalls: readonly NestedCall[];
}): MentionAnswer {
  const { args, failed, isComplete } = readCustomToolCall(group.packets);
  const agentId = args?.agent_id;
  return {
    agentId: typeof agentId === "number" ? agentId : null,
    textCalls: group.nestedCalls.filter(isTextCall),
    failed,
    answered: hasResult(group.packets),
    complete: isComplete,
  };
}

/** The agent's text, each step a paragraph, without thinking tokens. */
export function mentionAnswerText(answer: MentionAnswer): string {
  return answer.textCalls
    .map((call) => removeThinkingTokens(getTextContent(call.packets)).trim())
    .filter(Boolean)
    .join("\n\n");
}

/** A named agent for its label; `name` is null when nothing knows it. */
export type MentionedAgent = Omit<AnswerAgent, "name"> & {
  name: string | null;
};

/**
 * The agent that a call names, for its label. The question's record keeps
 * the name the agent had then, so a deleted agent, or one the viewer cannot
 * load (a shared chat), still shows its name; its avatar is the fallback.
 * Without a record, the name comes from the viewer's agents, else null.
 */
export function mentionedAgent(
  agentId: number | null,
  mentions: readonly MessageMention[] | undefined,
  agents: readonly MinimalAgent[]
): MentionedAgent | null {
  if (agentId === null) return null;
  const loaded = agents.find((agent) => agent.id === agentId);
  const recorded = mentions?.find(
    (mention) => mention.type === "agent" && mention.persona_id === agentId
  );
  const name = (recorded?.name || loaded?.name) ?? null;
  return loaded ? { ...loaded, name } : { id: agentId, name };
}

/** Whether the question names an agent other than the chat's own, so the
 * response opens with that agent's answer. */
export function namesOtherAgents(
  mentions: readonly MessageMention[] | undefined,
  chatAgentId: number
): boolean {
  return (
    mentions?.some(
      (mention) =>
        mention.type === "agent" && mention.persona_id !== chatAgentId
    ) ?? false
  );
}

interface LabelledMessage {
  type: string;
  mentions?: readonly MessageMention[];
  agent?: { id: number } | null;
}

/** Whether the chat's answers name their agent: only when a question names
 * another agent, or an answer comes from an agent other than the chat's. A
 * chat that only its own agent answers names it in the title already. */
export function chatNeedsAgentLabels(
  messages: readonly LabelledMessage[],
  chatAgentId: number
): boolean {
  return messages.some((message) =>
    message.type === "user"
      ? namesOtherAgents(message.mentions, chatAgentId)
      : // A live answer has no saved agent yet: the chat's agent writes it.
        (message.agent?.id ?? chatAgentId) !== chatAgentId
  );
}

function textOf(packets: readonly Packet[]): string {
  return removeThinkingTokens(getTextContent([...packets])).trim();
}

/** The text of each group of `packets`, by `key`, as paragraphs. */
function paragraphs(
  packets: readonly Packet[],
  key: (packet: Packet) => string
): string {
  const groups = new Map<string, Packet[]>();
  for (const packet of packets) {
    const group = groups.get(key(packet));
    if (group) group.push(packet);
    else groups.set(key(packet), [packet]);
  }
  return [...groups.values()].map(textOf).filter(Boolean).join("\n\n");
}

/** A part of a saved response that names agents, at its turn. */
export type MentionResponsePart =
  | {
      kind: "answer";
      turnIndex: number;
      agentId: number | null;
      text: string;
      failed: boolean;
      answered: boolean;
    }
  | { kind: "own"; turnIndex: number; text: string };

/**
 * A saved response's parts in turn order: each named agent's answer and the
 * chat agent's own text of each turn. Null for a response that names no
 * agent. After a quiet end (`QuietEnd`), the chat agent's text after the last
 * answer is left out, as the chat hides it.
 */
export function mentionResponseParts(
  packets: readonly Packet[]
): MentionResponsePart[] | null {
  const starts = packets.filter(isMentionCallPacket);
  if (starts.length === 0) return null;
  const answers: MentionResponsePart[] = starts.map((start) => {
    const { turn_index, tab_index } = start.placement;
    const call = packets.filter(
      ({ placement }) =>
        placement.turn_index === turn_index &&
        (placement.tab_index ?? 0) === (tab_index ?? 0)
    );
    const own = call.filter((packet) => !isNestedPacket(packet));
    const { args, failed } = readCustomToolCall(own);
    const agentId = args?.agent_id;
    return {
      kind: "answer",
      turnIndex: turn_index,
      agentId: typeof agentId === "number" ? agentId : null,
      text: paragraphs(call.filter(isNestedPacket), (packet) =>
        String(packet.placement.sub_turn_index)
      ),
      failed,
      answered: hasResult(own),
    };
  });
  // The rule of AgentMessage.tsx:buildSectionSegments for a quiet end, on packets.
  const quietEnd = packets.some(
    (packet) => packet.obj.type === PacketType.QUIET_END
  );
  const lastAnswerTurn = Math.max(...answers.map((part) => part.turnIndex));
  const ownByTurn = new Map<number, Packet[]>();
  for (const packet of packets) {
    if (isNestedPacket(packet)) continue;
    const turn = packet.placement.turn_index;
    if (quietEnd && turn > lastAnswerTurn) continue;
    const group = ownByTurn.get(turn);
    if (group) group.push(packet);
    else ownByTurn.set(turn, [packet]);
  }
  const own: MentionResponsePart[] = [...ownByTurn].flatMap(
    ([turnIndex, group]) => {
      const text = paragraphs(
        group,
        ({ placement }) => `${placement.turn_index}-${placement.tab_index ?? 0}`
      );
      return text ? [{ kind: "own" as const, turnIndex, text }] : [];
    }
  );
  // Stable: at one turn, an answer comes before the chat agent's text.
  return [...answers, ...own].sort((a, b) => a.turnIndex - b.turnIndex);
}
