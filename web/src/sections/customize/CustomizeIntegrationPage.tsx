"use client";

import { useTranslations } from "next-intl";
import { PageLoader } from "@opal/loaders";
import { Text } from "@opal/components";
import { SvgEdit } from "@opal/icons";
import { richNodes } from "@opal/utils";
import { useNavigation, useSearchParams } from "@opal/navigation";
import { customizeTabHref, integrationHref } from "@/lib/customize/paths";
import IntegrationAdminMenu from "@/sections/integrations/IntegrationAdminMenu";
import { integrationDetailHref } from "@/lib/integrations/utils";
import MoreMenu from "@/sections/customize/MoreMenu";
import {
  useMemberActionPolicies,
  useMemberIntegrations,
  useOwnIntegrationConfiguration,
  useOwnsPrivateIntegration,
  useSaveIntegrationDescription,
} from "@/lib/integrations/hooks";
import IntegrationConfigurationTab from "@/sections/integrations/IntegrationConfigurationTab";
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
  const adminCopy = useTranslations("admin.integrations.detail.overview");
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
  // Customize is personal setup: it changes and deletes only the user's own
  // private integration, on the member routes, for a manager too.
  const ownsPrivate = useOwnsPrivateIntegration(integration);

  const requestedTab = searchParams.get("tab");
  const tab =
    requestedTab === "actions" || requestedTab === "configuration"
      ? requestedTab
      : "overview";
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
            {ownsPrivate && (
              <IntegrationAdminMenu
                integration={{ ...integration, can_delete: true }}
                own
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
              header
              allowDisconnect
              hideReason
            />
            {/* A manager sets access, sign-in and actions on the admin page. */}
            {integration.access.can_manage && (
              <MoreMenu
                header
                label={adminCopy("menu")}
                items={[
                  {
                    kind: "action",
                    id: "edit",
                    icon: SvgEdit,
                    title: detailCopy("edit"),
                    href: integrationDetailHref(integration.id),
                  },
                ]}
              />
            )}
          </>
        )
      }
      tabs={
        integration
          ? [
              {
                value: "overview" as const,
                label: tabCopy("overview"),
                // An open description draft stays across a tab change.
                keepMounted: true,
                content: (
                  <IntegrationOverview
                    integration={integration}
                    ownsPrivate={ownsPrivate}
                  />
                ),
              },
              ...(ownsPrivate
                ? [
                    {
                      value: "configuration" as const,
                      label: tabCopy("configuration"),
                      // Unsaved Configuration drafts stay across a tab change.
                      keepMounted: true,
                      content: (
                        <OwnIntegrationConfiguration
                          integrationId={integration.id}
                        />
                      ),
                    },
                  ]
                : []),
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

interface OwnIntegrationConfigurationProps {
  integrationId: number;
}

/** The Configuration tab of the user's own private integration, from the
 * member route. */
function OwnIntegrationConfiguration({
  integrationId,
}: OwnIntegrationConfigurationProps) {
  const t = useTranslations("customize.integrationPage");
  const { data, error } = useOwnIntegrationConfiguration(integrationId);
  if (data) return <IntegrationConfigurationTab integration={data} own />;
  if (error)
    return (
      <Text as="p" font="main-ui-body" color="text-03">
        {t("configurationLoadFailed")}
      </Text>
    );
  return <PageLoader />;
}

interface IntegrationPanelProps {
  integration: MemberIntegration;
  /** The user changes it on the member routes. */
  ownsPrivate: boolean;
}

/** The description beside the facts, as on a skill or plugin page, then
 * the plugins that use it. */
function IntegrationOverview({
  integration,
  ownsPrivate,
}: IntegrationPanelProps) {
  const t = useTranslations("customize.integrationPage");
  const overviewCopy = useTranslations("admin.integrations.detail.overview");
  const labels = useIntegrationLabels();
  const saveDescription = useSaveIntegrationDescription(integration.id, true);

  return (
    <>
      <DetailOverview
        description={{
          text: integration.description,
          edit: ownsPrivate
            ? {
                value: integration.description,
                placeholder: overviewCopy("descriptionPlaceholder"),
                onSave: saveDescription,
              }
            : undefined,
        }}
        facts={[
          { label: t("overview.type"), value: labels.shape(integration) },
          {
            label: t("overview.signIn"),
            value: richNodes(<AccessMode integration={integration} />),
          },
          // The server address is a setup detail of the person who added it.
          integration.created_by_you &&
            !!integration.server_url && {
              label: t("overview.url"),
              value: integration.server_url,
              mono: true,
              oneLine: true,
            },
        ]}
      />
      {integration.created_by_you && !ownsPrivate && (
        <LockedNote manages={integration.access.can_manage} />
      )}
      <UsedByPlugins integrationId={integration.id} panel="customize" />
    </>
  );
}

interface LockedNoteProps {
  manages: boolean;
}

/** Why the user's own integration has no Configuration tab and no Delete
 * here: it is given to others, or the user cannot add integrations now. */
function LockedNote({ manages }: LockedNoteProps) {
  const t = useTranslations("customize.integrationPage");
  const { isGlobalHolder: canCreate } = usePermissionAuthority(
    Permission.CREATE_INTEGRATIONS
  );
  const reason = !canCreate ? "permission" : manages ? "manager" : "shared";
  return (
    <Text as="p" font="secondary-body" color="text-03">
      {t("lockedNote", { reason })}
    </Text>
  );
}
