"use client";

import { useFormatter, useTranslations } from "next-intl";
import { richNodes } from "@opal/utils";
import { useNavigation, useSearchParams } from "@opal/navigation";
import { customizeTabHref, integrationHref } from "@/lib/customize/paths";
import IntegrationAdminMenu from "@/sections/integrations/IntegrationAdminMenu";
import {
  useMemberActionPolicies,
  useMemberIntegrations,
} from "@/lib/integrations/hooks";
import UsedByPlugins from "@/sections/plugins/UsedByPlugins";
import { DetailOverview } from "@/sections/customize/CustomizeDetailLayout";
import type { MemberIntegration } from "@/lib/integrations/types";
import CustomizePanel from "@/sections/customize/CustomizePanel";
import { useIntegrationLabels } from "@/sections/integrations/integrationLabels";
import {
  AccessMode,
  IntegrationStatus,
} from "@/sections/customize/IntegrationAccessControls";
import AlwaysAllowList from "@/sections/plugins/AlwaysAllowList";
import IntegrationConnectButton from "@/sections/plugins/IntegrationConnectButton";
import { useListCrumb } from "@/sections/customize/useListCrumb";
import { useRequiredBadge } from "@/sections/customize/CustomizeList";
import { useIntegrationDescription } from "@/lib/customize/hooks";
import { usePermissionAuthority } from "@/lib/permissions/hooks";
import { Permission } from "@/lib/types";

interface CustomizeIntegrationPageProps {
  integrationId: number;
}

export default function CustomizeIntegrationPage({
  integrationId,
}: CustomizeIntegrationPageProps) {
  const t = useTranslations("customize.integrationPage");
  const listCrumb = useListCrumb("integrations");
  const detailCopy = useTranslations("customize.detail");
  const tabCopy = useTranslations("customize.integrationPage.tabs");
  const navigation = useNavigation();
  const searchParams = useSearchParams();
  const { data, error, isLoading, isValidating } = useMemberIntegrations();
  const integration = data?.find((item) => item.id === integrationId);
  // The Actions tab shows once the integration is known to have actions,
  // or with its error and Retry when they failed to load; the tab reads the
  // same cached list.
  const actions = useMemberActionPolicies(
    integration && integration.access.reason !== "no_access"
      ? integration.id
      : null
  );
  const showActions =
    (actions.data?.actions.length ?? 0) > 0 ||
    (actions.error !== undefined && !actions.data);

  const requiredBadge = useRequiredBadge(integration?.access.required ?? false);
  // A manager deletes through the admin route. A creator uses the member
  // route, which needs create:integrations outright.
  const { isGlobalHolder: canCreate } = usePermissionAuthority(
    Permission.CREATE_INTEGRATIONS
  );
  const manages = integration?.access.can_manage ?? false;
  const canDelete = integration?.private_to_you && (manages || canCreate);

  const tab = searchParams.get("tab") === "actions" ? "actions" : "overview";
  const pageHref = integrationHref(integrationId);
  return (
    <CustomizePanel
      trail={[listCrumb]}
      title={integration?.name ?? ""}
      badge={requiredBadge}
      loading={!integration && (isLoading || isValidating)}
      error={error && !data ? t("loadFailed") : false}
      notFound={
        data &&
        !integration &&
        detailCopy("notFoundMessage", { kind: "integration" })
      }
      status={integration && <IntegrationStatus integration={integration} />}
      actions={
        integration && (
          <>
            {canDelete && (
              <IntegrationAdminMenu
                integration={{ ...integration, can_delete: true }}
                own={!manages}
                placement="header"
                onDeleted={() =>
                  navigation.go(customizeTabHref("integrations"))
                }
              />
            )}
            <IntegrationConnectButton
              integration={integration}
              returnPath={pageHref}
              prominence="primary"
              allowDisconnect
              hideReason
            />
          </>
        )
      }
      tabs={
        integration
          ? [
              {
                value: "overview" as const,
                label: tabCopy("overview"),
                content: <IntegrationOverview integration={integration} />,
              },
              ...(showActions
                ? [
                    {
                      value: "actions" as const,
                      label: tabCopy("actions"),
                      content: (
                        <AlwaysAllowList integrationId={integration.id} />
                      ),
                    },
                  ]
                : []),
            ]
          : undefined
      }
      tab={tab}
      onTabChange={(next) =>
        navigation.go(
          next === "overview" ? pageHref : `${pageHref}?tab=${next}`,
          { replace: true, scroll: false }
        )
      }
    />
  );
}

interface IntegrationPanelProps {
  integration: MemberIntegration;
}

/** The description beside the facts, as on a skill or plugin page, then
 * the plugins that use it. */
function IntegrationOverview({ integration }: IntegrationPanelProps) {
  const t = useTranslations("customize.integrationPage");
  const labels = useIntegrationLabels();
  const describe = useIntegrationDescription();
  const format = useFormatter();

  return (
    <>
      <DetailOverview
        description={{ text: describe(integration) ?? null }}
        facts={[
          { label: t("overview.type"), value: labels.shape(integration) },
          {
            label: t("overview.signIn"),
            value: richNodes(<AccessMode integration={integration} />),
          },
          // A catalog integration has a server for each product: the
          // Overview names the products that are on, not one server.
          integration.products.length > 0 && {
            label: t("overview.products"),
            value: format.list(
              integration.products.map((product) => product.name)
            ),
          },
          !!integration.server_url && {
            label: t("overview.url"),
            value: integration.server_url,
            mono: true,
            oneLine: true,
          },
        ]}
      />
      <UsedByPlugins integrationId={integration.id} panel="customize" />
    </>
  );
}
