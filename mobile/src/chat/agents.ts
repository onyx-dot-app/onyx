import type { AgentUserState } from "@onyx-ai/shared/api";

import type { DocumentSource } from "@/chat/sources";
import type { ToolSnapshot } from "@/chat/tools";

export const DEFAULT_AGENT_ID = 0;

export interface AgentStarterMessage {
  name: string;
  message: string;
}

export type AgentInstallationPolicy = "REQUIRED" | "DEFAULT" | "AVAILABLE";

export interface AgentLabel {
  id: number;
  name: string;
}

// Selection subset of MinimalPersonaSnapshot; rich fields added when a slice needs them.
// `tools` + `knowledge_sources` already ride the /persona wire (persona/models.py:202,212);
// the input-bar controls consume them.
export interface MinimalAgent {
  id: number;
  name: string;
  description: string;
  starter_messages: AgentStarterMessage[] | null;
  uploaded_image_id: string | null;
  icon_name: string | null;
  is_public: boolean;
  is_listed: boolean;
  /** The organization's setting from `/persona`. `withUserPolicies` replaces
   * it with the signed-in user's own setting. */
  installation_policy: AgentInstallationPolicy;
  /** On for the signed-in user (added, Required, or On by default and not
   * turned off). Set by `withUserPolicies`; absent for a guest. */
  active?: boolean;
  builtin_persona: boolean;
  display_priority: number | null;
  labels: AgentLabel[];
  tools: ToolSnapshot[];
  knowledge_sources: DocumentSource[];
}

// Required and on-by-default agents. The admin sets this on Admin → Agents.
export function isRecommendedAgent(agent: MinimalAgent): boolean {
  return (
    agent.installation_policy === "REQUIRED" ||
    agent.installation_policy === "DEFAULT"
  );
}

// The signed-in user's own setting of each agent, from `/persona/states`: a
// group can make an agent Required that is Available for everyone. An agent
// with no state is one the user cannot turn on, so it is not recommended.
export function withUserPolicies(
  agents: MinimalAgent[],
  states: AgentUserState[],
): MinimalAgent[] {
  const byId = new Map(states.map((state) => [state.persona_id, state]));
  return agents.map((a) => {
    const state = byId.get(a.id);
    const policy = state?.installation_policy;
    return {
      ...a,
      installation_policy:
        policy === "REQUIRED" || policy === "DEFAULT" ? policy : "AVAILABLE",
      active: state?.active ?? false,
    };
  });
}

// Explicit `pinned_assistants` (in order, unknown ids dropped), or — when null/undefined —
// recommended agents excluding id 0. An empty array stays empty (no fallback).
export function resolvePinnedAgents(
  agents: MinimalAgent[],
  pinnedIds: number[] | null | undefined,
): MinimalAgent[] {
  if (agents.length === 0) return [];
  if (pinnedIds == null) {
    return agents.filter(
      (a) => isRecommendedAgent(a) && a.id !== DEFAULT_AGENT_ID,
    );
  }
  return pinnedIds
    .map((id) => agents.find((a) => a.id === id))
    .filter((a): a is MinimalAgent => a != null);
}

export interface LiveAgentInputs {
  agents: MinimalAgent[];
  pinnedAgents: MinimalAgent[];
  disableDefaultAssistant: boolean;
  selectedAgentId: number | null;
  sessionPersonaId: number | null;
}

// Precedence: existing session's persona → explicit selection → default (id 0 when enabled,
// else first pinned, then first recommended, then first available).
export function resolveLiveAgent({
  agents,
  pinnedAgents,
  disableDefaultAssistant,
  selectedAgentId,
  sessionPersonaId,
}: LiveAgentInputs): MinimalAgent | null {
  if (agents.length === 0) return null;

  if (sessionPersonaId != null) {
    return agents.find((a) => a.id === sessionPersonaId) ?? null;
  }

  if (selectedAgentId != null) {
    const selected = agents.find((a) => a.id === selectedAgentId);
    if (
      selected &&
      !(disableDefaultAssistant && selected.id === DEFAULT_AGENT_ID)
    ) {
      return selected;
    }
  }

  // An agent that is on for the user; a guest has no states, so the
  // organization's recommendation stands in.
  const recommended = agents.find(
    (a) => a.id !== DEFAULT_AGENT_ID && (a.active ?? isRecommendedAgent(a)),
  );

  if (disableDefaultAssistant) {
    const nonDefaultPinned = pinnedAgents.filter(
      (a) => a.id !== DEFAULT_AGENT_ID,
    );
    const nonDefaultAvailable = agents.filter((a) => a.id !== DEFAULT_AGENT_ID);
    return (
      nonDefaultPinned[0] ??
      recommended ??
      nonDefaultAvailable[0] ??
      agents[0] ??
      null
    );
  }

  const unified = agents.find((a) => a.id === DEFAULT_AGENT_ID);
  if (unified) return unified;
  return pinnedAgents[0] ?? recommended ?? agents[0] ?? null;
}

export function agentMatchesSearch(
  agent: MinimalAgent,
  query: string,
): boolean {
  const needle = query.trim().toLowerCase();
  if (!needle) return true;
  if (agent.name.toLowerCase().includes(needle)) return true;
  return agent.labels.some((l) => l.name.toLowerCase().includes(needle));
}

// Drops builtins, splits into recommended/all sections, each sorted by descending id.
export function splitAgentsForGallery(
  agents: MinimalAgent[],
  query: string,
): { recommended: MinimalAgent[]; all: MinimalAgent[] } {
  const byIdDesc = (a: MinimalAgent, b: MinimalAgent) => b.id - a.id;
  const visible = agents
    .filter((a) => !a.builtin_persona)
    .filter((a) => agentMatchesSearch(a, query));
  return {
    recommended: visible.filter(isRecommendedAgent).sort(byIdDesc),
    all: visible.filter((a) => !isRecommendedAgent(a)).sort(byIdDesc),
  };
}

// Pinned agents minus id 0, plus the active agent when it isn't already pinned (so the open
// chat's agent stays visible/highlightable).
export function buildAgentRail(
  pinnedAgents: MinimalAgent[],
  allAgents: MinimalAgent[],
  currentAgentId: number | null,
): MinimalAgent[] {
  const rail = pinnedAgents.filter((a) => a.id !== DEFAULT_AGENT_ID);
  if (
    currentAgentId != null &&
    currentAgentId !== DEFAULT_AGENT_ID &&
    !rail.some((a) => a.id === currentAgentId)
  ) {
    const current = allAgents.find((a) => a.id === currentAgentId);
    if (current) return [...rail, current];
  }
  return rail;
}
