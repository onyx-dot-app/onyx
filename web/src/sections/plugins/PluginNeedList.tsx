"use client";

import { useMemo, useState } from "react";
import { useTranslations } from "next-intl";
import { useSWRConfig } from "swr";
import { Button, Table, Text, type TableColumn } from "@opal/components";
import { Section, toast } from "@opal/layouts";
import { SvgPlug, SvgPlus } from "@opal/icons";
import { useNavigation, usePathname, useSearchParams } from "@opal/navigation";
import { locationKey } from "@/app/app/services/submitLocation";
import { isPluginPagePath, newIntegrationHref } from "@/lib/customize/paths";
import { useMemberIntegrations } from "@/lib/integrations/hooks";
import { setIntegrationEnabled } from "@/lib/integrations/svc";
import type { MemberIntegration } from "@/lib/integrations/types";
import { usePermissionAuthority } from "@/lib/permissions/hooks";
import {
  liveNeedState,
  needAction,
  needTransport,
  type PluginNeedAction,
} from "@/lib/plugins/needs";
import type { PluginNeed } from "@/lib/plugins/types";
import { SWR_KEYS } from "@/lib/swr-keys";
import { Permission } from "@/lib/types";
import IntegrationConnectButton from "@/sections/plugins/IntegrationConnectButton";
import { AdminNameCell } from "@/sections/customize/AdminTable";
import {
  integrationLogo,
  serverBrandLogo,
} from "@/sections/integrations/integrationLogo";

interface NeedActionControlProps {
  need: PluginNeed;
  action: PluginNeedAction;
  /** An organization-wide manager adds the integration for everyone. */
  canAddForOrganization: boolean;
  onChanged?: () => void;
}

function NeedActionControl({
  need,
  action,
  canAddForOrganization,
  onChanged,
}: NeedActionControlProps) {
  const t = useTranslations("plugins.needs");
  const { mutate } = useSWRConfig();
  const navigation = useNavigation();
  const pathname = usePathname();
  // A sign-in that continues in this tab returns to the page as it shows.
  const returnPath = locationKey(pathname, useSearchParams());
  const [busy, setBusy] = useState(false);

  async function turnOn(integration: MemberIntegration) {
    setBusy(true);
    try {
      await setIntegrationEnabled(integration.id, true);
      await mutate(SWR_KEYS.integrations);
      onChanged?.();
    } catch (failure) {
      toast.error(
        failure instanceof Error && failure.message
          ? failure.message
          : t("turnOn.failed", { name: integration.name })
      );
    } finally {
      setBusy(false);
    }
  }

  switch (action.kind) {
    case "none":
      return null;
    case "turnOn":
      return (
        <Button
          size="md"
          prominence="secondary"
          disabled={busy}
          aria-label={t("turnOn.ariaLabel", { name: need.name })}
          onClick={() => void turnOn(action.integration)}
        >
          {t("turnOn.label")}
        </Button>
      );
    case "signIn":
      return (
        <IntegrationConnectButton
          integration={action.integration}
          returnPath={returnPath}
          onConnected={onChanged}
        />
      );
    case "add":
      return (
        <Button
          size="md"
          prominence="secondary"
          icon={SvgPlus}
          aria-label={t("add.ariaLabel", { name: need.name })}
          onClick={() => {
            if (!need.url) return;
            const returnTo = `${pathname}?tab=integrations`;
            navigation.go(
              newIntegrationHref(
                {
                  name: need.name,
                  serverUrl: need.url,
                  transport: needTransport(need),
                  forOrganization: canAddForOrganization,
                  returnTo: isPluginPagePath(returnTo) ? returnTo : undefined,
                },
                canAddForOrganization
              )
            );
          }}
        >
          {t("add.label")}
        </Button>
      );
    case "askAdmin":
      return (
        <Text font="secondary-body" color="text-03">
          {t("note.askAdmin")}
        </Text>
      );
    default: {
      const unhandled: never = action;
      return unhandled;
    }
  }
}

interface Row {
  need: PluginNeed;
  integration: MemberIntegration | undefined;
  state: ReturnType<typeof liveNeedState>;
}

interface PluginNeedListProps {
  needs: readonly PluginNeed[];
  interactive: boolean;
  onChanged?: () => void;
}

export default function PluginNeedList({
  needs,
  interactive,
  onChanged,
}: PluginNeedListProps) {
  const t = useTranslations("plugins.needs");
  const integrations = useMemberIntegrations();
  const { isGlobalHolder, isScopedManager } = usePermissionAuthority(
    Permission.MANAGE_ACTIONS
  );
  const canAddIntegrations = isGlobalHolder || isScopedManager;
  const rows = useMemo((): Row[] => {
    const byId = new Map(
      (integrations.data ?? []).map((integration) => [
        integration.id,
        integration,
      ])
    );
    return needs.map((need) => {
      const integration =
        need.integration_id === null
          ? undefined
          : byId.get(need.integration_id);
      return { need, integration, state: liveNeedState(need, integration) };
    });
  }, [needs, integrations.data]);

  const columns = useMemo(
    (): TableColumn<Row>[] => [
      {
        kind: "display",
        id: "name",
        title: t("columns.name"),
        width: { weight: 60 },
        cell: ({ need, integration }) => (
          <AdminNameCell
            icon={
              integration
                ? integrationLogo(integration)
                : (need.url && serverBrandLogo(need.name, need.url)) || SvgPlug
            }
            title={need.name}
            description={
              need.url ??
              (need.url_problem
                ? t(`urlProblem.${need.url_problem}`)
                : need.transport === "stdio"
                  ? t("localServer")
                  : t("noUrl"))
            }
          />
        ),
      },
      {
        kind: "display",
        id: "status",
        title: t("columns.status"),
        width: { weight: 18 },
        cell: ({ state }) => (
          <Text
            font="main-ui-body"
            color={state === "on" ? "text-04" : "text-03"}
            maxLines={1}
          >
            {t(`state.${state}`)}
          </Text>
        ),
      },
      ...(interactive
        ? [
            {
              kind: "display" as const,
              id: "action",
              title: "",
              width: { weight: 22 },
              cell: ({ need, integration, state }: Row) => (
                <Section flexDirection="row" justifyContent="end" height="auto">
                  <NeedActionControl
                    need={need}
                    action={needAction(state, integration, canAddIntegrations)}
                    canAddForOrganization={isGlobalHolder}
                    onChanged={onChanged}
                  />
                </Section>
              ),
            },
          ]
        : []),
    ],
    [t, interactive, canAddIntegrations, isGlobalHolder, onChanged]
  );

  return (
    <Table
      label={t("label")}
      appearance="list"
      pageSize={false}
      items={rows}
      columns={columns}
      getRowId={(row) => row.need.name}
    />
  );
}
