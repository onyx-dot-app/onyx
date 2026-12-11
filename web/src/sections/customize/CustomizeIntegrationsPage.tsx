"use client";

import { useMemo } from "react";
import { useLocale, useTranslations } from "next-intl";
import { SvgUnPlugged } from "@opal/illustrations";
import { useParams, usePathname, useSearchParams } from "@opal/navigation";
import { locationKey } from "@/lib/routes";
import {
  groupBySection,
  searchItems,
  sortByName,
} from "@/lib/customize/catalog";
import { integrationHref, customizeTabHref } from "@/lib/customize/paths";
import { useMcpApps, useMemberIntegrations } from "@/lib/integrations/hooks";
import type { McpApp, MemberIntegration } from "@/lib/integrations/types";
import { usePermissionAuthority } from "@/lib/permissions/hooks";
import { Permission } from "@/lib/types";
import AddIntegrationMenu from "@/sections/integrations/AddIntegrationMenu";
import AddIntegrationPage from "@/sections/integrations/AddIntegrationPage";
import {
  integrationLogo,
  mcpAppLogo,
} from "@/sections/integrations/integrationLogo";
import { integrationSearchText } from "@/lib/customize/integrations";
import { useIntegrationStateCopy } from "@/sections/integrations/integrationLabels";
import { useIntegrationDescription } from "@/lib/customize/hooks";
import CustomizeIntegrationPage from "@/sections/customize/CustomizeIntegrationPage";
import { IntegrationCardControl } from "@/sections/customize/IntegrationAccessControls";
import {
  CustomizeCatalog,
  CustomizeEmpty,
  useCatalogQuery,
  type CatalogCard,
} from "@/sections/customize/CustomizeList";

/** A card of the Integrations catalog: an integration, or an app of the
 * catalog that the user does not have yet. */
type IntegrationCatalogItem =
  | { type: "integration"; integration: MemberIntegration }
  | { type: "app"; app: McpApp };

export default function CustomizeIntegrationsPage() {
  const t = useTranslations("customize.integrations");
  const locale = useLocale();
  const describe = useIntegrationDescription();
  const stateCopy = useIntegrationStateCopy();
  const params = useParams<{ integrationId?: string }>();
  const pathname = usePathname();
  const openAdd = pathname.endsWith("/new");
  const selected = Number(params.integrationId);
  const { data, error, isLoading } = useMemberIntegrations();
  const apps = useMcpApps("member");
  const { isGlobalHolder, isScopedManager } = usePermissionAuthority(
    Permission.MANAGE_ACTIONS
  );
  const canAdd = isGlobalHolder || isScopedManager;
  const [query, setQuery] = useCatalogQuery("integrations");
  // A sign-in that continues in this tab returns to the list as it shows.
  const returnPath = locationKey(
    customizeTabHref("integrations"),
    useSearchParams()
  );

  // The app of each integration that is an app of the catalog.
  const appOf = useMemo(
    () =>
      new Map(
        (apps.data ?? []).flatMap((app): [number, McpApp][] =>
          app.integration_id === null ? [] : [[app.integration_id, app]]
        )
      ),
    [apps.data]
  );

  // The integrations the member sees and the apps that nobody set up yet, by
  // name. An app that is set up for other people only comes as its
  // integration's No access row, so it shows once.
  const items = useMemo(
    () =>
      sortByName<IntegrationCatalogItem>(
        [
          ...(data ?? []).map((integration) => ({
            type: "integration" as const,
            integration,
          })),
          ...(apps.data ?? [])
            .filter(
              (app) =>
                app.integration_id === null && app.access.reason !== "no_access"
            )
            .map((app) => ({ type: "app" as const, app })),
        ],
        (item) => (item.type === "app" ? item.app.name : item.integration.name),
        locale
      ),
    [data, apps.data, locale]
  );

  // An integration and the add form are subpages in place of the catalog.
  if (Number.isInteger(selected) && selected > 0)
    return <CustomizeIntegrationPage key={selected} integrationId={selected} />;
  if (openAdd) return <AddIntegrationPage />;

  // A user who gets Set up reads what the item is, not "Ask your admin".
  function description(item: IntegrationCatalogItem): string | undefined {
    if (item.type === "app")
      return (
        (item.app.can_set_up && stateCopy.needsSetup(item.app.access)
          ? null
          : stateCopy.memberReason(item.app.access)) ?? item.app.description
      );
    const { access } = item.integration;
    return (
      (access.can_manage && stateCopy.needsSetup(access)
        ? null
        : stateCopy.integrationReason(item.integration)) ??
      describe(item.integration)
    );
  }

  function card(item: IntegrationCatalogItem): CatalogCard {
    if (item.type === "app") {
      const { app } = item;
      return {
        id: `app:${app.key}`,
        icon: mcpAppLogo(app),
        title: app.name,
        description: description(item),
        control: (
          <IntegrationCardControl target={{ app }} returnPath={returnPath} />
        ),
      };
    }
    const { integration } = item;
    const app = appOf.get(integration.id);
    return {
      id: String(integration.id),
      icon: app ? mcpAppLogo(app) : integrationLogo(integration),
      title: integration.name,
      description: description(item),
      href: integrationHref(integration.id),
      control: (
        <IntegrationCardControl
          target={{ integration }}
          returnPath={returnPath}
        />
      ),
    };
  }
  const sections = groupBySection(
    searchItems(items, query, locale, (item) =>
      item.type === "app"
        ? `${item.app.name}\n${description(item) ?? ""}`
        : integrationSearchText(item.integration, description(item))
    ),
    (item) => ({
      // An app of the catalog stays From Onyx, also once it is set up.
      category:
        item.type === "app" || appOf.has(item.integration.id)
          ? "builtin"
          : item.integration.created_by_you
            ? "mine"
            : "organization",
    }),
    locale
  ).map((section) => ({ ...section, items: section.items.map(card) }));

  return (
    <CustomizeCatalog
      tab="integrations"
      query={query}
      onQueryChange={setQuery}
      sections={sections}
      // Discover and Created by you, as on Skills and Plugins, for a user
      // who can add integrations.
      canCreate={canAdd}
      empty={items.length === 0}
      emptyState={
        <CustomizeEmpty
          illustration={SvgUnPlugged}
          title={t("empty.title")}
          description={
            canAdd ? t("empty.descriptionCanAdd") : t("empty.description")
          }
        />
      }
      loading={isLoading || apps.isLoading}
      error={error || apps.error ? t("loadFailed") : false}
      adminLink={canAdd}
      controls={canAdd && <AddIntegrationMenu from="customize" />}
    />
  );
}
