"use client";

import { useUser } from "@/providers/UserProvider";
import { ADMIN_ROUTES } from "@/lib/admin-routes";
import { hasPermission } from "@/lib/permissions/utils";
import type { ReactNode } from "react";
import { useTranslations } from "next-intl";
import { PageLoader } from "@opal/loaders";
import { Text, type DropdownMenuItem } from "@opal/components";
import { richNodes } from "@opal/utils";
import { useNavigation, useSearchParams } from "@opal/navigation";
import { customizeTabHref, integrationHref } from "@/lib/customize/paths";
import { placeItem } from "@/lib/customize/placement";
import { integrationDetailHref } from "@/lib/integrations/utils";
import { canConnect, signsInAgain } from "@/lib/integrations/connect";
import {
  useIntegrationConnect,
  useIntegrationDisconnect,
  useIntegrationDelete,
  useMemberActionPolicies,
  useMemberIntegrations,
  useOwnIntegrationConfiguration,
  useOpenConfiguration,
  useOwnsPrivateIntegration,
  useRenameIntegration,
} from "@/lib/integrations/hooks";
import IntegrationConfigurationTab, {
  configurationSections,
} from "@/sections/integrations/IntegrationConfigurationTab";
import IntegrationDetailsSections from "@/sections/integrations/IntegrationDetailsSections";
import { DetailOverview } from "@/sections/customize/CustomizeDetailLayout";
import UsedByPlugins from "@/sections/plugins/UsedByPlugins";
import type {
  AdminIntegrationDetail,
  MemberIntegration,
} from "@/lib/integrations/types";
import CustomizePanel from "@/sections/customize/CustomizePanel";
import { useIntegrationLabels } from "@/sections/integrations/integrationLabels";
import {
  AccessMode,
  connectVerb,
  IntegrationStatus,
  useIntegrationMenuItems,
} from "@/sections/customize/IntegrationAccessControls";
import MemberActionsTab from "@/sections/customize/MemberActionsTab";
import { integrationToggle } from "@/sections/customize/integrationToggle";
import IntegrationCredentialsModal from "@/sections/plugins/IntegrationCredentialsModal";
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
  const headerCopy = useTranslations("customize.detail.header");
  const connectionCopy = useTranslations("plugins.member.connection");
  const placementCopy = useTranslations("customize.catalog.placement");
  const stateCopy = useTranslations("customize.catalog.state");
  const navigation = useNavigation();
  const searchParams = useSearchParams();
  const { data, error, isLoading, isValidating } = useMemberIntegrations(true, {
    includeExamples: true,
  });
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
  // A user who opens the admin integrations edits every integration there,
  // their own too; the Configuration tab is for a member's own one.
  const { adminCapabilities } = useUser();
  const canOpenAdmin = hasPermission(
    adminCapabilities,
    ADMIN_ROUTES.INTEGRATIONS.requiredPermission
  );
  const rename = useRenameIntegration(integrationId, true);
  const { data: ownDetail } = useOwnIntegrationConfiguration(
    ownsPrivate ? integrationId : null
  );
  // Configuration shows once its settings are known to hold a section, such
  // as for a catalog app with one product and Connect as its sign-in.
  const sections = ownDetail ? configurationSections(ownDetail, true) : null;
  const showConfiguration =
    ownsPrivate &&
    !canOpenAdmin &&
    (sections === null ||
      sections.apps ||
      sections.signIn ||
      sections.advanced);

  const requestedTab = searchParams.get("tab");
  const tab =
    requestedTab === "actions" || requestedTab === "configuration"
      ? requestedTab
      : "overview";
  const pageHref = integrationHref(integrationId);
  function selectTab(next: "overview" | "configuration" | "actions") {
    navigation.go(next === "overview" ? pageHref : `${pageHref}?tab=${next}`, {
      replace: true,
      scroll: false,
    });
  }
  const { target, openConfiguration } = useOpenConfiguration(
    tab === "configuration",
    () => selectTab("configuration")
  );
  const connection = useIntegrationConnect(integration, {
    returnPath: pageHref,
  });
  const disconnection = useIntegrationDisconnect(integration);
  const deletion = useIntegrationDelete({
    integration: { id: integrationId, name: integration?.name ?? "" },
    own: true,
    onDeleted: () => navigation.go(customizeTabHref("integrations")),
  });
  const access = integration?.access;
  const placement = integration
    ? placeItem({ kind: "integration", integration })
    : null;
  // The row's action names the header's Connect: Reconnect a sign-in that
  // broke, Finish setup of the user's own integration.
  const verb = connectVerb(placement);
  const primary = placement?.primary ?? null;
  const menuItems = useIntegrationMenuItems(
    integration,
    placement,
    disconnection
  );
  // The header's "…": Move to organization, and Disconnect of a sign-in
  // that broke, which has Reconnect in place of the toggle.
  const overflow = [
    menuItems.move,
    access?.state !== "connected" ? menuItems.disconnect : null,
  ].filter((item): item is DropdownMenuItem => item !== null);
  const connectLabel =
    primary === "finishSetup"
      ? placementCopy("actions.finishSetup")
      : connectionCopy(
          primary === "reconnect" ? "reconnect.label" : "connect.label"
        );
  return (
    <CustomizePanel
      trail={[listCrumb]}
      title={integration?.name ?? ""}
      onTitleSave={ownsPrivate ? rename : undefined}
      badge={requiredBadge}
      loading={!integration && (isLoading || isValidating)}
      error={error && !data ? t("loadFailed") : false}
      notFound={
        data &&
        !integration &&
        detailCopy("notFoundMessage", { kind: "integration" })
      }
      status={integration && <IntegrationStatus integration={integration} />}
      header={
        integration &&
        access && {
          // A user who opens the admin integrations edits every one there;
          // a member edits their own private one on Configuration.
          edit: canOpenAdmin
            ? {
                label: headerCopy("manageInAdmin"),
                href: integrationDetailHref(integration.id),
              }
            : showConfiguration
              ? {
                  label: headerCopy("edit", { kind: "integration" }),
                  onClick: () => selectTab("configuration"),
                }
              : undefined,
          // Customize changes and deletes only the user's own private
          // integration, on the member routes, for a manager too.
          remove: ownsPrivate
            ? {
                label: headerCopy("delete", { kind: "integration" }),
                disabled: deletion.busy,
                onClick: deletion.ask,
              }
            : undefined,
          primary: integrationToggle(
            access.state === "connected"
              ? {
                  kind: "connected",
                  required: access.required,
                  busy: connection.busy || disconnection.disconnecting,
                  disconnect: disconnection.disconnect,
                }
              : // The status line gives the reason when Connect cannot help.
                canConnect(integration)
                ? {
                    kind: "connect",
                    busy: connection.busy || disconnection.disconnecting,
                    connect: connection.connect,
                  }
                : { kind: "none" },
            connection.focusRef,
            {
              connect: connectLabel,
              disconnect: connectionCopy("disconnect.label"),
              connectAria:
                primary === "finishSetup"
                  ? undefined
                  : connectionCopy(
                      signsInAgain(access)
                        ? "reconnect.ariaLabel"
                        : "connect.ariaLabel",
                      { name: integration.name }
                    ),
              disconnectAria: connectionCopy("disconnect.ariaLabel", {
                name: integration.name,
              }),
            }
          ),
          overflow:
            overflow.length > 0
              ? {
                  label: stateCopy("menuLabel", { name: integration.name }),
                  items: overflow,
                }
              : undefined,
        }
      }
      tabs={
        integration
          ? [
              {
                value: "overview" as const,
                label: tabCopy("overview"),
                // Unsaved Overview edits stay across a tab change.
                keepMounted: true,
                content: (
                  <IntegrationOverview
                    integration={integration}
                    onEditSignIn={
                      showConfiguration && sections?.signIn !== false
                        ? () => openConfiguration("signIn")
                        : undefined
                    }
                    ownsPrivate={ownsPrivate}
                  />
                ),
              },
              ...(showConfiguration
                ? [
                    {
                      value: "configuration" as const,
                      label: tabCopy("configuration"),
                      // Unsaved Configuration drafts stay across a tab change.
                      keepMounted: true,
                      content: (
                        <OwnIntegrationDetail integrationId={integration.id}>
                          {(detail) => (
                            <IntegrationConfigurationTab
                              integration={detail}
                              target={target}
                              own
                            />
                          )}
                        </OwnIntegrationDetail>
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
                        <MemberActionsTab integrationId={integration.id} />
                      ),
                    },
                  ]
                : []),
            ]
          : undefined
      }
      tab={tab}
      onTabChange={selectTab}
    >
      {connection.credentials && (
        <IntegrationCredentialsModal {...connection.credentials} verb={verb} />
      )}
      {deletion.modal}
      {disconnection.modal}
    </CustomizePanel>
  );
}

interface OwnIntegrationDetailProps {
  integrationId: number;
  children: (detail: AdminIntegrationDetail) => ReactNode;
}

/** The settings of the user's own private integration, from the member
 * route, with a loader while they load. */
function OwnIntegrationDetail({
  integrationId,
  children,
}: OwnIntegrationDetailProps) {
  const t = useTranslations("customize.integrationPage");
  const { data, error } = useOwnIntegrationConfiguration(integrationId);
  if (data) return children(data);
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
  /** Opens the Sign-in section on Configuration, for the user's own private
   * integration. */
  onEditSignIn?: () => void;
  ownsPrivate: boolean;
  /** The header names the plugins that use it, in place of Disconnect. */
}

/** The description beside the facts, as on the admin page, then the
 * plugins that use it. The user's own private integration edits its URL and
 * description in place. */
function IntegrationOverview({
  integration,
  onEditSignIn,
  ownsPrivate,
}: IntegrationPanelProps) {
  const overviewCopy = useTranslations("admin.integrations.detail.overview");
  const labels = useIntegrationLabels();
  const facts = [
    { label: overviewCopy("type"), value: labels.shape(integration) },
    {
      label: overviewCopy("signIn"),
      value: richNodes(<AccessMode integration={integration} />),
      edit: onEditSignIn && {
        label: overviewCopy("editSignIn"),
        onClick: onEditSignIn,
      },
    },
    // The server address is a setup detail of the person who added it; the
    // owner edits it beside the facts.
    integration.created_by_you &&
      !ownsPrivate &&
      !!integration.server_url && {
        label: overviewCopy("url", { shape: integration.shape }),
        value: integration.server_url,
        mono: true,
        oneLine: true,
      },
  ];

  return (
    <>
      {ownsPrivate ? (
        <DetailOverview
          main={
            <>
              <OwnIntegrationDetail integrationId={integration.id}>
                {(detail) => (
                  <IntegrationDetailsSections integration={detail} own />
                )}
              </OwnIntegrationDetail>
              <UsedByPlugins integrationId={integration.id} panel="customize" />
            </>
          }
          facts={facts}
        />
      ) : (
        <DetailOverview
          description={{ text: integration.description }}
          facts={facts}
        >
          <UsedByPlugins integrationId={integration.id} panel="customize" />
        </DetailOverview>
      )}
      {/* The header's Manage in Admin already says where it changes. */}
      {integration.created_by_you &&
        !ownsPrivate &&
        !integration.access.can_manage && <LockedNote />}
    </>
  );
}

/** Why the user's own integration has no Configuration tab and no Delete
 * here, for a user with no Manage in Admin: it is shared, or the user cannot
 * add integrations now. */
function LockedNote() {
  const t = useTranslations("customize.integrationPage");
  const { isGlobalHolder: canCreate } = usePermissionAuthority(
    Permission.CREATE_INTEGRATIONS
  );
  const reason = canCreate ? "shared" : "permission";
  return (
    <Text as="p" font="secondary-body" color="text-03">
      {t("lockedNote", { reason })}
    </Text>
  );
}
