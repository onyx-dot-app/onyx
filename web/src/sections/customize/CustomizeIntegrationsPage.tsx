"use client";

import { useMemo } from "react";
import { useLocale, useTranslations } from "next-intl";
import { SvgUnPlugged } from "@opal/illustrations";
import {
  useNavigation,
  useParams,
  usePathname,
  useSearchParams,
} from "@opal/navigation";
import { locationKey } from "@/lib/routes";
import {
  groupBySection,
  searchItems,
  sortByName,
} from "@/lib/customize/catalog";
import {
  integrationCardDescription,
  integrationSearchText,
  listIntegrations,
  type IntegrationRow,
} from "@/lib/customize/integrations";
import {
  addIntegrationHref,
  integrationHref,
  customizeTabHref,
} from "@/lib/customize/paths";
import { useMemberIntegrations } from "@/lib/integrations/hooks";
import { integrationDetailHref } from "@/lib/integrations/utils";
import type { MemberIntegration } from "@/lib/integrations/types";
import { usePermissionAuthority } from "@/lib/permissions/hooks";
import { useUser } from "@/providers/UserProvider";
import { Permission } from "@/lib/types";
import AddIntegrationMenu from "@/sections/integrations/AddIntegrationMenu";
import AddIntegrationPage from "@/sections/integrations/AddIntegrationPage";
import { integrationLogo } from "@/sections/integrations/integrationLogo";
import {
  useIntegrationCatalog,
  type IntegrationCatalogApp,
} from "@/sections/integrations/useIntegrationCatalog";
import { useIntegrationDescription } from "@/lib/customize/hooks";
import CustomizeIntegrationPage from "@/sections/customize/CustomizeIntegrationPage";
import { IntegrationCardControl } from "@/sections/customize/IntegrationAccessControls";
import {
  CustomizeCatalog,
  CustomizeEmpty,
  InstallControl,
  useCatalogQuery,
  type CatalogCard,
} from "@/sections/customize/CustomizeList";

/** A card of the Integrations catalog: an integration, or an app that Onyx
 * provides and nobody added yet. */
type IntegrationCatalogItem =
  | ({ type: "integration" } & IntegrationRow)
  | { type: "app"; app: IntegrationCatalogApp };

export default function CustomizeIntegrationsPage() {
  const t = useTranslations("customize.integrations");
  const locale = useLocale();
  const describe = useIntegrationDescription();
  const navigation = useNavigation();
  const params = useParams<{ integrationId?: string }>();
  const pathname = usePathname();
  const openAdd = pathname.endsWith("/new");
  const selected = Number(params.integrationId);
  const { data, error, isLoading } = useMemberIntegrations();
  const { isGlobalHolder, isScopedManager } = usePermissionAuthority(
    Permission.MANAGE_ACTIONS
  );
  const canAdd = isGlobalHolder || isScopedManager;
  const { isAdmin } = useUser();
  const [query, setQuery] = useCatalogQuery("integrations");
  // A sign-in that continues in this tab returns to the list as it shows.
  const returnPath = locationKey(
    customizeTabHref("integrations"),
    useSearchParams()
  );
  // Ready-made apps that nobody set up show only to users who can set
  // them up.
  const catalog = useIntegrationCatalog(canAdd);

  // The integrations the member sees and the apps to set up, by name.
  const items = useMemo(
    () =>
      sortByName<IntegrationCatalogItem>(
        [
          ...listIntegrations(data ?? []).map((row) => ({
            type: "integration" as const,
            ...row,
          })),
          ...catalog.items.map((app) => ({ type: "app" as const, app })),
        ],
        (item) => (item.type === "app" ? item.app.name : item.integration.name),
        locale
      ),
    [data, catalog.items, locale]
  );

  // An integration and the add form are subpages in place of the catalog.
  if (Number.isInteger(selected) && selected > 0)
    return <CustomizeIntegrationPage key={selected} integrationId={selected} />;
  if (openAdd) return <AddIntegrationPage />;

  function card(item: IntegrationCatalogItem): CatalogCard {
    if (item.type === "app") {
      const href = addIntegrationHref({ kind: "preset", id: item.app.id });
      return {
        id: item.app.id,
        icon: item.app.icon,
        title: item.app.name,
        description: describe({ preset_id: item.app.id }),
        href,
        control: (
          <InstallControl
            state="setUp"
            name={item.app.name}
            onInstall={() => navigation.go(href)}
          />
        ),
      };
    }
    const { integration, state } = item;
    return {
      id: String(integration.id),
      icon: integrationLogo(integration),
      title: integration.name,
      description: integrationCardDescription(item, describe),
      // One that waits for setup opens its admin page, which sets it up.
      href:
        state === "needsSetup"
          ? integrationDetailHref(integration.id)
          : integrationHref(integration.id),
      control: (
        <IntegrationCardControl
          integration={integration}
          state={state}
          returnPath={returnPath}
        />
      ),
    };
  }
  const sections = groupBySection(
    searchItems(items, query, locale, (item) =>
      item.type === "app"
        ? `${item.app.name}\n${describe({ preset_id: item.app.id }) ?? ""}`
        : integrationSearchText(item, describe)
    ),
    (item) => ({
      // The user's own integration is "Created by you" even when everyone
      // can use it; any other is the organization's.
      category:
        item.type === "app"
          ? "builtin"
          : item.integration.access.is_owner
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
      loading={isLoading || catalog.loading}
      error={error || catalog.failed ? t("loadFailed") : false}
      adminLink={isAdmin}
      controls={canAdd && <AddIntegrationMenu from="customize" />}
    />
  );
}
