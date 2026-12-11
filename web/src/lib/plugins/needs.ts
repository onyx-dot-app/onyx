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

/** The identity of a need view. Names of integrations are not unique. The
 * server groups the needs of one integration, or of one catalog entry that
 * no integration serves, into one view; other needs keep a view each, also
 * two needs with one URL. */
export function needKey(
  need: Pick<PluginNeed, "integration_id" | "catalog_key" | "url" | "name">
): string {
  if (need.integration_id !== null) return `integration:${need.integration_id}`;
  if (need.catalog_key !== null) return `catalog:${need.catalog_key}`;
  return `need:${JSON.stringify([need.name, need.url])}`;
}

/** The member still has to act on the need or the integration: it is not
 * connected, or a product that it uses is off in its integration. */
export function needUnmet(
  need: Pick<IntegrationAccess, "state" | "reason">
): boolean {
  return need.state !== "connected" || need.reason === "product_off";
}

export function needsAttention(needs: readonly PluginNeed[]): boolean {
  return needs.some((need) => need.supported && needUnmet(need));
}

export function needTransport(
  need: Pick<PluginNeed, "transport">
): "STREAMABLE_HTTP" | "SSE" {
  return need.transport === "sse" ? "SSE" : "STREAMABLE_HTTP";
}
