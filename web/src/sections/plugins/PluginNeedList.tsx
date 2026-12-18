"use client";

import { isFixtureId } from "@/lib/dev/fixtureIds";

import { useMemo } from "react";
import { useTranslations } from "next-intl";
import { Button, Text, type TableColumn } from "@opal/components";
import { Section } from "@opal/layouts";
import { SvgPlug, SvgSettings } from "@opal/icons";
import { useNavigation, usePathname, useSearchParams } from "@opal/navigation";
import { locationKey } from "@/lib/routes";
import {
  integrationHref,
  isPluginPagePath,
  newIntegrationHref,
} from "@/lib/customize/paths";
import { usePanel } from "@/lib/customize/hooks";
import { useMemberIntegrations } from "@/lib/integrations/hooks";
import type { MemberIntegration } from "@/lib/integrations/types";
import { integrationDetailHref } from "@/lib/integrations/utils";
import { liveNeedAccess, needKey, needTransport } from "@/lib/plugins/needs";
import type { PluginNeedView } from "@onyx-ai/shared/api";
import IntegrationConnectButton, {
  useConnectsEntryPersonally,
} from "@/sections/plugins/IntegrationConnectButton";
import AdminTable, { AdminNameCell } from "@/sections/customize/AdminTable";
import { useIntegrationStateCopy } from "@/sections/integrations/integrationLabels";
import MemberReasonText from "@/sections/integrations/MemberReasonText";
import {
  integrationLogo,
  serverBrandLogo,
} from "@/sections/integrations/integrationLogo";

interface Row {
  need: PluginNeedView;
  integration: MemberIntegration | undefined;
  access: ReturnType<typeof liveNeedAccess>;
  /** The integration's page in the panel, when the viewer can open it. */
  href:
    | ReturnType<typeof integrationDetailHref>
    | ReturnType<typeof integrationHref>
    | null;
}

interface NeedControlProps {
  row: Row;
  onChanged?: () => void;
}

/** The action of one row: the one member control of the integration or the
 * catalog entry, or for a server that no catalog entry serves, Set up or the
 * reason line. A product that is off in its integration offers Set up to a
 * user who can turn it on. A component of its own keeps the table's columns
 * stable between renders. */
function NeedControl({
  row: { need, integration, access },
  onChanged,
}: NeedControlProps) {
  const setUpCopy = useTranslations("admin.integrations.catalog");
  const stateCopy = useIntegrationStateCopy();
  const navigation = useNavigation();
  const pathname = usePathname();
  // A sign-in that continues in this tab returns to the page as it shows.
  const returnPath = locationKey(pathname, useSearchParams());
  const setUpProduct = access.reason === "product_off" && need.can_set_up;
  return (integration || need.catalog_key) && !setUpProduct ? (
    <IntegrationConnectButton
      {...(integration
        ? { integration }
        : {
            entry: {
              key: need.catalog_key ?? "",
              name: need.name,
              can_set_up: need.can_set_up,
            },
          })}
      returnPath={returnPath}
      onConnected={onChanged}
    />
  ) : need.can_set_up &&
    (need.integration_id !== null
      ? setUpProduct || stateCopy.needsSetup(access)
      : Boolean(need.url)) ? (
    <Button
      size="md"
      prominence="secondary"
      icon={SvgSettings}
      aria-label={setUpCopy("setUpLabel", { name: need.name })}
      onClick={() => {
        // The member list can be pending or leave out an integration that
        // needs setup: Set up opens that integration.
        if (need.integration_id !== null) {
          navigation.go(
            integrationDetailHref(need.integration_id, "configuration")
          );
          return;
        }
        const returnTo = `${pathname}?tab=integrations`;
        navigation.go(
          newIntegrationHref({
            name: need.name,
            serverUrl: need.url ?? "",
            transport: needTransport(need),
            returnTo: isPluginPagePath(returnTo) ? returnTo : undefined,
          })
        );
      }}
    >
      {setUpCopy("setUp")}
    </Button>
  ) : (
    <MemberReasonText access={access} />
  );
}

interface PluginNeedListProps {
  needs: readonly PluginNeedView[];
  interactive: boolean;
  /** A click on a row opens its integration. The plugin page's Integrations
   * tab sets it; elsewhere, only the control in each row acts. */
  openRows?: boolean;
  onChanged?: () => void;
  /** Inside a preview, a dialog or another tab: the footer shows only when
   * the rows need a second page. */
  embedded?: boolean;
}

/** The integrations that a plugin needs, one row for each, with the member
 * state that the server computes and the one member control. A catalog
 * entry or a server that no integration serves offers Set up to a user who
 * can add it. */
export default function PluginNeedList({
  needs,
  interactive,
  openRows = false,
  onChanged,
  embedded = false,
}: PluginNeedListProps) {
  const t = useTranslations("plugins.needs");
  const columnsCopy = useTranslations("admin.integrations.columns");
  const integrationsCopy = useTranslations("admin.integrations");
  const stateCopy = useIntegrationStateCopy();
  const integrations = useMemberIntegrations(true, {
    includeExamples: needs.some((need) => isFixtureId(need.integration_id)),
  });
  const panel = usePanel();
  const navigation = useNavigation();
  const connectsPersonally = useConnectsEntryPersonally();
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
      // Admin opens each integration that the viewer can set up, as Set up
      // does; Customize opens each integration in the member list.
      const href =
        panel === "admin"
          ? need.integration_id !== null && need.can_set_up
            ? integrationDetailHref(need.integration_id)
            : null
          : integration
            ? integrationHref(integration.id)
            : null;
      // A catalog entry the member connects as their own is not connected
      // yet, not unavailable.
      const personal =
        !integration &&
        need.integration_id === null &&
        !!need.catalog_key &&
        connectsPersonally(need);
      return {
        need,
        integration,
        access: personal
          ? { state: "not_connected", reason: null, message: null }
          : liveNeedAccess(need, integration),
        href,
      };
    });
  }, [needs, integrations.data, panel, connectsPersonally]);

  // The table remounts its cells when the columns change, so they are kept
  // between renders.
  const columns = useMemo(
    (): TableColumn<Row>[] => [
      {
        kind: "display",
        id: "name",
        title: columnsCopy("name"),
        width: { weight: 50 },
        cell: ({ need, integration, access }) => (
          <AdminNameCell
            icon={
              integration
                ? integrationLogo(integration)
                : (need.url && serverBrandLogo(need.name, need.url)) || SvgPlug
            }
            title={need.name}
            // An integration or a catalog entry has a server for each
            // product, so only a server that neither serves shows its URL.
            description={
              access.reason === "product_off"
                ? (stateCopy.memberReason(access) ?? undefined)
                : need.integration_id !== null || need.catalog_key
                  ? undefined
                  : (need.url ??
                    (need.url_problem
                      ? t(`urlProblem.${need.url_problem}`)
                      : need.transport === "stdio"
                        ? t("localServer")
                        : t("noUrl")))
            }
          />
        ),
      },
      {
        kind: "display",
        id: "state",
        title: columnsCopy("state"),
        width: { weight: 18 },
        cell: ({ access }) => (
          <Text
            font="main-ui-body"
            color={stateCopy.memberColor(access.state)}
            maxLines={1}
            overflowTooltip
          >
            {stateCopy.memberLabel(access.state)}
          </Text>
        ),
      },
      ...(interactive
        ? [
            {
              kind: "display" as const,
              id: "action",
              title: "",
              width: { weight: 32 },
              cell: (row: Row) => (
                <Section flexDirection="row" justifyContent="end" height="auto">
                  <NeedControl row={row} onChanged={onChanged} />
                </Section>
              ),
            },
          ]
        : []),
    ],
    [t, columnsCopy, stateCopy, interactive, onChanged]
  );

  return (
    <AdminTable
      label={t("label")}
      items={rows}
      columns={columns}
      getRowId={(row) => needKey(row.need)}
      onRowClick={(row) => row.href && navigation.go(row.href)}
      canClickRow={(row) => interactive && openRows && row.href !== null}
      getRowLabel={(row) => integrationsCopy("open", { name: row.need.name })}
      {...(embedded && { footer: false })}
    />
  );
}
