"use client";

import { useTranslations } from "next-intl";
import { useSWRConfig } from "swr";
import { Text } from "@opal/components";
import { Section, toast } from "@opal/layouts";
import { richNodes } from "@opal/utils";
import {
  integrationInstallState,
  integrationSignInProblem,
} from "@/lib/customize/integrations";
import { useNavigation, useSearchParams } from "@opal/navigation";
import { integrationHref } from "@/lib/customize/paths";
import {
  useMemberActionPolicies,
  useMemberIntegrations,
} from "@/lib/integrations/hooks";
import { updateIntegration } from "@/lib/integrations/svc";
import { SWR_KEYS } from "@/lib/swr-keys";
import UsedByPlugins from "@/sections/plugins/UsedByPlugins";
import { DetailOverview } from "@/sections/customize/CustomizeDetailLayout";
import type { MemberIntegration } from "@/lib/integrations/types";
import CustomizePanel from "@/sections/customize/CustomizePanel";
import { useIntegrationLabels } from "@/sections/integrations/integrationLabels";
import {
  AccessMode,
  IntegrationActions,
  IntegrationStatus,
  useIntegrationStateReason,
} from "@/sections/customize/IntegrationAccessControls";
import AlwaysAllowList from "@/sections/plugins/AlwaysAllowList";
import { useListCrumb } from "@/sections/customize/useListCrumb";
import { useRequiredBadge } from "@/sections/customize/CustomizeList";
import { useIntegrationDescription } from "@/lib/customize/hooks";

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
    integration && integration.access.state !== "no_access"
      ? integration.id
      : null
  );
  const showActions =
    (actions.data?.actions.length ?? 0) > 0 ||
    (actions.error !== undefined && !actions.data);

  const requiredBadge = useRequiredBadge(
    integration && integrationInstallState(integration)
  );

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
      status={
        integration && <IntegrationPanelStatus integration={integration} />
      }
      actions={integration && <IntegrationActions integration={integration} />}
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
  const overviewCopy = useTranslations("admin.integrations.detail.overview");
  const labels = useIntegrationLabels();
  const describe = useIntegrationDescription();
  const { mutate } = useSWRConfig();
  // The server hides the owner of an integration the user has no access to.
  const owner = integration.access.is_owner
    ? t("overview.you")
    : integration.access.shared_with_everyone
      ? t("overview.organization")
      : integration.access.owner_email;

  async function saveDescription(next: string | null) {
    try {
      await updateIntegration(integration.id, { description: next });
      await Promise.all([
        mutate(SWR_KEYS.integrations),
        mutate(SWR_KEYS.adminIntegrations),
      ]);
      toast.success(overviewCopy("descriptionSaved"));
    } catch (error) {
      toast.error(
        error instanceof Error ? error.message : overviewCopy("saveFailed")
      );
      throw error;
    }
  }

  return (
    <>
      <DetailOverview
        description={{
          text: describe(integration) ?? null,
          edit: integration.access.can_manage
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
          owner !== null && { label: t("overview.owner"), value: owner },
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

function IntegrationPanelStatus({ integration }: IntegrationPanelProps) {
  const stateReason = useIntegrationStateReason();
  const reason = stateReason(integration);
  // Install on a sign-in that works needs no line; a broken one says why.
  const showState =
    integrationInstallState(integration) !== "install" ||
    integrationSignInProblem(integration) !== null;
  if (!showState && !reason) return null;
  return (
    <Section gap={0.5} alignItems="start" height="auto">
      {showState && (
        <Text as="p" font="main-ui-body" color="text-03">
          {richNodes(<IntegrationStatus integration={integration} />)}
        </Text>
      )}
      {reason && (
        <Text as="p" font="secondary-body" color="text-03">
          {reason}
        </Text>
      )}
    </Section>
  );
}
