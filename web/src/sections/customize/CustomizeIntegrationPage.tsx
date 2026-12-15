"use client";

import type { ReactNode } from "react";
import { useTranslations } from "next-intl";
import { PageLoader } from "@opal/loaders";
import { Text } from "@opal/components";
import { SvgEdit } from "@opal/icons";
import { useNavigation, useSearchParams } from "@opal/navigation";
import { customizeTabHref, integrationHref } from "@/lib/customize/paths";
import IntegrationAdminMenu from "@/sections/integrations/IntegrationAdminMenu";
import { integrationDetailHref } from "@/lib/integrations/utils";
import MoreMenu from "@/sections/customize/MoreMenu";
import {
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
import IntegrationSection, {
  IntegrationColumns,
  IntegrationSectionRow,
} from "@/sections/integrations/IntegrationSection";
import UsedByPlugins from "@/sections/plugins/UsedByPlugins";
import type {
  AdminIntegrationDetail,
  MemberIntegration,
} from "@/lib/integrations/types";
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
  const rename = useRenameIntegration(integrationId, true);
  const { data: ownDetail } = useOwnIntegrationConfiguration(
    ownsPrivate ? integrationId : null
  );
  // Configuration shows once its settings are known to hold a section, such
  // as for a catalog app with one product and Connect as its sign-in.
  const sections = ownDetail ? configurationSections(ownDetail, true) : null;
  const showConfiguration =
    ownsPrivate &&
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
                        <AlwaysAllowList integrationId={integration.id} />
                      ),
                    },
                  ]
                : []),
            ]
          : undefined
      }
      tab={tab}
      onTabChange={selectTab}
    />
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
}

/** The description beside the facts, as on the admin page, then the
 * plugins that use it. The user's own private integration edits its URL and
 * description in place. */
function IntegrationOverview({
  integration,
  onEditSignIn,
  ownsPrivate,
}: IntegrationPanelProps) {
  const detailCopy = useTranslations("customize.detail");
  const addCopy = useTranslations("admin.integrations.add");
  const overviewCopy = useTranslations("admin.integrations.detail.overview");
  const labels = useIntegrationLabels();

  return (
    <>
      <IntegrationColumns
        main={
          ownsPrivate ? (
            <OwnIntegrationDetail integrationId={integration.id}>
              {(detail) => (
                <IntegrationDetailsSections integration={detail} own />
              )}
            </OwnIntegrationDetail>
          ) : (
            <IntegrationSection title={addCopy("details.title")}>
              <IntegrationSectionRow label={addCopy("description.title")}>
                <Text
                  as="p"
                  font="main-ui-body"
                  color={integration.description ? "text-04" : "text-03"}
                >
                  {integration.description || detailCopy("noDescription")}
                </Text>
              </IntegrationSectionRow>
            </IntegrationSection>
          )
        }
        facts={
          <IntegrationSection title={overviewCopy("facts")}>
            <IntegrationSectionRow label={overviewCopy("type")}>
              <Text font="main-ui-body">{labels.shape(integration)}</Text>
            </IntegrationSectionRow>
            <IntegrationSectionRow
              label={overviewCopy("signIn")}
              edit={
                onEditSignIn && {
                  label: overviewCopy("editSignIn"),
                  onClick: onEditSignIn,
                }
              }
            >
              <AccessMode integration={integration} />
            </IntegrationSectionRow>
            {/* The server address is a setup detail of the person who added
                it; the owner edits it beside the facts. */}
            {integration.created_by_you &&
              !ownsPrivate &&
              !!integration.server_url && (
                <IntegrationSectionRow
                  label={overviewCopy("url", { shape: integration.shape })}
                >
                  <Text font="main-ui-mono" maxLines={1} overflowTooltip>
                    {integration.server_url}
                  </Text>
                </IntegrationSectionRow>
              )}
          </IntegrationSection>
        }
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
