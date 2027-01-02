import { type Packet, PacketType } from "@/app/app/services/streamingModels";
import type { MinimalAgent } from "@/lib/agents/types";
import { agents } from "@/lib/dev/catalogExamples";

const [example] = agents;
if (!example) throw new Error("The local examples have no agent.");

/** A local example agent with no owner, and `over`. */
export function makeAgent(over: Partial<MinimalAgent> = {}): MinimalAgent {
  return { ...example!, owner: null, owner_group: null, ...over };
}

/** The server's call that runs a named agent at turn 0, with the agent's
 * answer nested under it. `result` is the call's result: the answer, an
 * error, or none (a stop or a time limit closed the call). */
export function mentionCall(
  tab: number,
  agentId: number,
  answer: string,
  result: "text" | "error" | null = "text"
): Packet[] {
  const at = { turn_index: 0, tab_index: tab, sub_turn_index: null };
  const nested = { turn_index: 0, tab_index: tab, sub_turn_index: 0 };
  return [
    {
      placement: at,
      obj: {
        type: PacketType.CUSTOM_TOOL_START,
        tool_name: "ask_mentioned_agent",
        display_name: "Ask agent",
      },
    },
    {
      placement: at,
      obj: {
        type: PacketType.CUSTOM_TOOL_ARGS,
        tool_name: "ask_mentioned_agent",
        tool_args: { agent_id: agentId },
      },
    },
    ...(answer
      ? ([
          {
            placement: nested,
            obj: {
              type: PacketType.MESSAGE_START,
              id: `answer-${agentId}`,
              content: "",
              final_documents: null,
            },
          },
          {
            placement: nested,
            obj: { type: PacketType.MESSAGE_DELTA, content: answer },
          },
          { placement: nested, obj: { type: PacketType.SECTION_END } },
        ] satisfies Packet[])
      : []),
    ...(result
      ? ([
          {
            placement: at,
            obj: {
              type: PacketType.CUSTOM_TOOL_DELTA,
              tool_name: "ask_mentioned_agent",
              response_type: result,
              data: result === "text" ? answer : undefined,
            },
          },
        ] satisfies Packet[])
      : []),
    { placement: at, obj: { type: PacketType.SECTION_END } },
  ];
}
