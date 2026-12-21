"use client";

import type { RefObject } from "react";
import type { OwnConnection } from "@/lib/integrations/hooks";
import type { HeaderPrimaryAction } from "@/sections/customize/CustomizePanel";

interface IntegrationToggleLabels {
  connect: string;
  disconnect: string;
  /** Accessible names that name the integration. */
  connectAria?: string;
  disconnectAria?: string;
}

/** The header toggle of an integration: Connect when Connect is the next
 * step, Disconnect when the user is connected and can disconnect. A required
 * integration has no toggle. */
export function integrationToggle(
  connection: OwnConnection,
  focusRef: RefObject<HTMLSpanElement | null>,
  labels: IntegrationToggleLabels
): HeaderPrimaryAction | undefined {
  if (connection.kind === "none") return undefined;
  // Both labels: while a request is in flight, the button keeps the label of
  // the action that was clicked, though the refresh can change the kind.
  const toggle = {
    onLabel: labels.disconnect,
    offLabel: labels.connect,
    onAriaLabel: labels.disconnectAria,
    offAriaLabel: labels.connectAria,
    pending: connection.busy,
  };
  if (connection.kind === "connect")
    return { ...toggle, on: false, onClick: connection.connect, focusRef };
  if (connection.required) return undefined;
  return { ...toggle, on: true, onClick: connection.disconnect };
}
