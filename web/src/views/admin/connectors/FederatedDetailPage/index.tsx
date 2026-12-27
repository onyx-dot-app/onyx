"use client";

import { notFound } from "@opal/navigation";
import { use } from "react";
import { SettingsLayouts } from "@opal/layouts";
import { useAdminRouteTitle } from "@/lib/adminNavLabels";
import { ADMIN_ROUTES } from "@/lib/admin-routes";
import { useFederatedConnector } from "@/lib/connectors/hooks";
import { FederatedConnectorForm } from "@/components/admin/federated/FederatedConnectorForm";

const route = ADMIN_ROUTES.INDEXING_STATUS;

export default function EditFederatedConnectorPage(props: {
  params: Promise<{ id: string }>;
}) {
  const params = use(props.params);
  const adminRouteTitle = useAdminRouteTitle();
  const { sourceType, connectorData, credentialSchema, isLoading, error } =
    useFederatedConnector(params.id);

  // The connector names the page, so the frame has the list's name until it
  // loads.
  if (isLoading || error) {
    return (
      <SettingsLayouts.Root loading={isLoading} error={error ?? false}>
        <SettingsLayouts.Header
          icon={route.icon}
          title={adminRouteTitle(route)}
          divider
        />
        <SettingsLayouts.Body />
      </SettingsLayouts.Root>
    );
  }

  if (!sourceType) notFound();

  return (
    <FederatedConnectorForm
      connector={sourceType}
      connectorId={parseInt(params.id)}
      preloadedConnectorData={connectorData ?? undefined}
      preloadedCredentialSchema={credentialSchema ?? undefined}
    />
  );
}
