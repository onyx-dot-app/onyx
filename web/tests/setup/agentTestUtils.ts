import type { MinimalAgent } from "@/lib/agents/types";
import { agents } from "@/lib/dev/catalogExamples";

const [example] = agents;
if (!example) throw new Error("The local examples have no agent.");

/** A local example agent with no owner, and `over`. */
export function makeAgent(over: Partial<MinimalAgent> = {}): MinimalAgent {
  return { ...example!, owner: null, owner_group: null, ...over };
}
