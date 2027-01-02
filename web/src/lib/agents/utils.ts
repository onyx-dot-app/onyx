import { User } from "@/lib/types";
import { checkUserIsNoAuthUser } from "@/lib/users/svc";
import { MinimalAgent, Agent } from "@/lib/agents/types";
import { DEFAULT_AGENT_ID } from "@/lib/constants";

/**
 * Returns true if the user owns the agent (directly or via an owner group —
 * the server-computed `user_permission` covers both). No-auth users are
 * treated as owning all non-builtin agents; built-ins are never owned.
 */
export function checkUserOwnsAgent(
  user: User | null,
  agent: MinimalAgent | Agent
): boolean {
  if (!user || agent.builtin_persona) return false;
  if (checkUserIsNoAuthUser(user.id)) return true;
  if (agent.user_permission != null) {
    return agent.user_permission === "OWNER";
  }
  return agent.owner?.id === user.id;
}

/**
 * Returns true if the user may edit the agent — owner, EDITOR-level sharee,
 * or admin (admins report EDITOR server-side).
 */
export function checkUserCanEditAgent(
  user: User | null,
  agent: MinimalAgent | Agent
): boolean {
  if (!user || agent.builtin_persona) return false;
  if (checkUserIsNoAuthUser(user.id)) return true;
  if (agent.user_permission != null) {
    return (
      agent.user_permission === "OWNER" || agent.user_permission === "EDITOR"
    );
  }
  // Fallback for payloads predating user_permission: only ownership is knowable
  return agent.owner?.id === user.id;
}

// TODO(ENG-3766): rename to agent
/** The avatar image of an agent. The route caches each URL for good, so the
 * image id goes in the URL: a new image gets a new URL. */
export function buildAgentAvatarUrl(agentId: number, imageId: string) {
  return `/api/persona/${agentId}/avatar?v=${encodeURIComponent(imageId)}`;
}

/**
 * Whether this is the built-in Assistant (id 0) rather than a chosen agent —
 * the "plain chat" case, which the UI shows without an agent description or a
 * named greeting.
 *
 * A missing agent is not the Assistant. Callers that treat an unresolved agent
 * as plain chat — to avoid flashing a named-agent layout for an agent that is
 * not there yet — should say so themselves.
 */
export function isAssistant(agent: MinimalAgent | undefined): boolean {
  return agent?.id === DEFAULT_AGENT_ID;
}

/** Whether the chat's agent is still unknown: the agents load, or agents
 * exist and their states load (the agent that is on comes from the states).
 * A failed or empty agent list is known at once. */
export function agentStillLoading(
  agentsLoading: boolean,
  agentCount: number,
  statesLoading: boolean
): boolean {
  return agentsLoading || (agentCount > 0 && statesLoading);
}
