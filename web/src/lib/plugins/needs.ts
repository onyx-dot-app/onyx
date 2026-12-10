import type {
  IntegrationAccess,
  MemberIntegration,
} from "@/lib/integrations/types";
import type { PluginNeed } from "@/lib/plugins/types";

/** The member state of a need: the live state of its integration, else the
 * state that the server sent. A product that is off in the integration keeps
 * its reason. */
export function liveNeedAccess(
  need: PluginNeed,
  integration: MemberIntegration | undefined
): Pick<IntegrationAccess, "state" | "reason" | "message"> {
  if (!integration)
    return { state: need.state, reason: need.reason, message: null };
  return need.reason === "product_off"
    ? { ...integration.access, reason: need.reason }
    : integration.access;
}

export function needsAttention(needs: readonly PluginNeed[]): boolean {
  return needs.some((need) => need.supported && need.state !== "connected");
}

export function needTransport(
  need: Pick<PluginNeed, "transport">
): "STREAMABLE_HTTP" | "SSE" {
  return need.transport === "sse" ? "SSE" : "STREAMABLE_HTTP";
}
