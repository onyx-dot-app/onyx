"use client";

import { useFormatter, useTranslations } from "next-intl";
import { IconTooltip, Text } from "@opal/components";
import { Section } from "@opal/layouts";
import type { RefObject } from "react";
import type { OwnConnection } from "@/lib/integrations/hooks";
import type { HeaderPrimary } from "@/sections/customize/CustomizePanel";

/** "Used by" in place of Disconnect, while an installed plugin needs the
 * integration. */
function UsedByText({ plugins }: { plugins: string[] }) {
  const t = useTranslations("plugins.member.connection");
  const format = useFormatter();
  const names = format.list(plugins);
  return (
    <Section
      flexDirection="row"
      justifyContent="end"
      alignItems="center"
      width="auto"
      height="auto"
      gap={0.25}
    >
      <Text font="secondary-body" color="text-03" wordWrap="whitespace-nowrap">
        {t("usedBy", { plugins: names })}
      </Text>
      <IconTooltip
        tooltip={t("usedByTooltip", { plugins: names })}
        aria-label={t("usedByTooltip", { plugins: names })}
      />
    </Section>
  );
}

interface IntegrationToggleLabels {
  connect: string;
  disconnect: string;
  /** Accessible names that name the integration. */
  connectAria?: string;
  disconnectAria?: string;
}

/** The header toggle of an integration: Connect when Connect is the next
 * step, Disconnect when the user is connected and can disconnect. A required
 * integration has no toggle; one that an installed plugin needs shows the
 * plugins in place of Disconnect. */
export function integrationToggle(
  connection: OwnConnection,
  focusRef: RefObject<HTMLSpanElement | null>,
  labels: IntegrationToggleLabels
): HeaderPrimary | undefined {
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
  if (connection.usedByPlugins.length > 0)
    return { reason: <UsedByText plugins={connection.usedByPlugins} /> };
  return { ...toggle, on: true, onClick: connection.disconnect };
}
