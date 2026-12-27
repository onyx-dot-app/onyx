import type { MemberIntegration } from "@/lib/integrations/types";

/** True when a chat uses the integration: a Required one is always on, and
 * any other one follows the chat's switch. */
export function isIntegrationOnInChat(
  integration: MemberIntegration,
  isIntegrationEnabled: (integrationId: number) => boolean
): boolean {
  return integration.access.required || isIntegrationEnabled(integration.id);
}

/** The integration as a chat of an agent uses it. The server decides which
 * integrations a chat uses: the default agent uses those that the user
 * turned on, and another agent uses its linked ones whatever the user's
 * on/off choice. So in a chat the choice is not a state: a working sign-in
 * is connected, and any other one is not connected. */
export function withChatAccess(
  integration: MemberIntegration
): MemberIntegration {
  const { access, status } = integration;
  if (access.reason !== "turned_off" && access.reason !== "never_connected")
    return integration;
  return {
    ...integration,
    access:
      status.state === "connected"
        ? { ...access, state: "connected", reason: null, message: null }
        : { ...access, reason: "never_connected" },
  };
}
