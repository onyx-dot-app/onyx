"use client";

import { useEffect, useMemo } from "react";
import { useLocale, useTranslations } from "next-intl";
import { richNodes } from "@opal/utils";
import { SvgUnPlugged } from "@opal/illustrations";
import { toast } from "@opal/layouts";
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
  integrationHref,
  customizeTabHref,
  setUpCatalogEntryHref,
} from "@/lib/customize/paths";
import {
  useIntegrationCatalog,
  useMemberIntegrations,
} from "@/lib/integrations/hooks";
import type {
  CatalogIntegrationView,
  MemberIntegration,
} from "@/lib/integrations/types";
import { canSetUpCatalogEntry } from "@/lib/integrations/utils";
import { usePermissionAuthority } from "@/lib/permissions/hooks";
import { useUser } from "@/providers/UserProvider";
import { Permission } from "@/lib/types";
import AddIntegrationMenu from "@/sections/integrations/AddIntegrationMenu";
import AddIntegrationPage from "@/sections/integrations/AddIntegrationPage";
import {
  integrationLogo,
  catalogLogo,
} from "@/sections/integrations/integrationLogo";
import { integrationSearchText } from "@/lib/customize/integrations";
import { useIntegrationStateCopy } from "@/sections/integrations/integrationLabels";
import MemberReasonText from "@/sections/integrations/MemberReasonText";
import { useIntegrationDescription } from "@/lib/customize/hooks";
import CustomizeIntegrationPage from "@/sections/customize/CustomizeIntegrationPage";
import {
  CatalogEntryCardControl,
  IntegrationCardControl,
} from "@/sections/customize/IntegrationAccessControls";
import {
  CustomizeCatalog,
  CustomizeEmpty,
  useCatalogQuery,
  type CatalogCard,
} from "@/sections/customize/CustomizeList";

/** A card of the Integrations list: an integration, or a catalog entry that
 * the user can set up as their own. */
type IntegrationCatalogItem =
  | { type: "integration"; integration: MemberIntegration }
  | { type: "entry"; entry: CatalogIntegrationView };

const isConnected = (item: IntegrationCatalogItem) =>
  item.type === "integration" && item.integration.access.state === "connected";

export default function CustomizeIntegrationsPage() {
  const t = useTranslations("customize.integrations");
  const locale = useLocale();
  const describe = useIntegrationDescription();
  const stateCopy = useIntegrationStateCopy();
  const params = useParams<{ integrationId?: string }>();
  const pathname = usePathname();
  const openAdd = pathname.endsWith("/new");
  const selected = Number(params.integrationId);
  const { data, error, isLoading } = useMemberIntegrations(true, {
    includeExamples: true,
  });
  const catalog = useIntegrationCatalog();
  const createAuthority = usePermissionAuthority(
    Permission.CREATE_INTEGRATIONS
  );
  // The member add route needs create:integrations outright. A group manager
  // sets up integrations for their groups on the admin page.
  const canAdd = createAuthority.isGlobalHolder;
  const { isUserLoading } = useUser();
  const navigation = useNavigation();
  // The add page opened by its URL: a user who cannot add goes to the list.
  const refuseAdd = openAdd && !canAdd && !isUserLoading;
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- redirects through the router, with a toast, when the add URL opens for a user who cannot add
  useEffect(() => {
    if (!refuseAdd) return;
    // Strict Mode runs the effect twice; the id keeps one toast.
    toast.error(t("cannotAdd"), { id: "customize-cannot-add" });
    navigation.go(customizeTabHref("integrations"), { replace: true });
  }, [refuseAdd, navigation, t]);
  const manageAuthority = usePermissionAuthority(Permission.MANAGE_ACTIONS);
  const canManage =
    manageAuthority.isGlobalHolder || manageAuthority.isScopedManager;
  const [query, setQuery] = useCatalogQuery("integrations");
  // A sign-in that continues in this tab returns to the list as it shows.
  const returnPath = locationKey(
    customizeTabHref("integrations"),
    useSearchParams()
  );

  const entries = useMemo(
    () => new Map((catalog.data ?? []).map((entry) => [entry.key, entry])),
    [catalog.data]
  );

  // Every integration that the member sees, and each catalog entry that the
  // user can set up as their own and does not see a usable integration of
  // yet, by name. A second card for the same app reads as a duplicate, but
  // an integration that the user has no access to cannot replace the setup.
  const items = useMemo(() => {
    const shownKeys = new Set(
      (data ?? [])
        .filter(
          (integration) =>
            !(
              integration.access.state === "not_available" &&
              integration.access.reason === "no_access"
            )
        )
        .map((integration) => integration.catalog_key)
    );
    return sortByName<IntegrationCatalogItem>(
      [
        ...(data ?? []).map((integration) => ({
          type: "integration" as const,
          integration,
        })),
        ...(catalog.data ?? [])
          .filter(
            (entry) =>
              canSetUpCatalogEntry(entry, "customize") &&
              !shownKeys.has(entry.key)
          )
          .map((entry) => ({ type: "entry" as const, entry })),
      ],
      (item) =>
        item.type === "entry" ? item.entry.name : item.integration.name,
      locale
    );
  }, [data, catalog.data, locale]);

  // An integration and the add form are subpages in place of the catalog.
  if (Number.isInteger(selected) && selected > 0)
    return <CustomizeIntegrationPage key={selected} integrationId={selected} />;
  if (openAdd) return canAdd ? <AddIntegrationPage /> : null;

  // A user who gets Set up reads what the item is, not "Ask your admin".
  function description(item: IntegrationCatalogItem): string | undefined {
    if (item.type === "entry") return item.entry.description;
    const { access } = item.integration;
    return (
      (access.can_manage && stateCopy.needsSetup(access)
        ? null
        : stateCopy.memberReason(access)) ?? describe(item.integration)
    );
  }

  function card(item: IntegrationCatalogItem): CatalogCard {
    if (item.type === "entry") {
      const { entry } = item;
      return {
        id: `catalog:${entry.key}`,
        icon: catalogLogo(entry),
        title: entry.name,
        description: description(item),
        href: setUpCatalogEntryHref(entry.key, "customize"),
        control: <CatalogEntryCardControl entry={entry} />,
      };
    }
    const { integration } = item;
    const text = description(item);
    const entry =
      integration.catalog_key === null
        ? undefined
        : entries.get(integration.catalog_key);
    return {
      id: String(integration.id),
      icon: entry ? catalogLogo(entry) : integrationLogo(integration),
      title: integration.name,
      badge: isConnected(item)
        ? { title: stateCopy.memberLabel("connected"), color: "success" }
        : undefined,
      description:
        text === stateCopy.memberReason(integration.access)
          ? richNodes(<MemberReasonText access={integration.access} />)
          : text,
      href: integrationHref(integration.id),
      control: (
        <IntegrationCardControl
          integration={integration}
          returnPath={returnPath}
        />
      ),
    };
  }
  const sections = groupBySection(
    searchItems(items, query, locale, (item) =>
      item.type === "entry"
        ? `${item.entry.name}\n${description(item) ?? ""}`
        : integrationSearchText(item.integration, description(item))
    ),
    (item) => ({
      // Created by you holds each integration that the user added, also one
      // from the catalog. From Onyx holds the catalog entries and the other
      // integrations from them.
      category:
        item.type === "integration" && item.integration.created_by_you
          ? "mine"
          : item.type === "entry" || item.integration.catalog_key !== null
            ? "builtin"
            : "organization",
    }),
    locale
  ).map((section) => ({
    ...section,
    // Created by you shows the connected integrations first. The sort is
    // stable, so each group keeps the name order.
    items: (section.id === "mine"
      ? [...section.items].sort((a, b) => +isConnected(b) - +isConnected(a))
      : section.items
    ).map(card),
  }));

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
      // The catalog only adds setup cards: while it loads or after it fails,
      // the integrations show without them.
      loading={isLoading}
      error={error ? t("loadFailed") : false}
      adminLink={canManage}
      controls={canAdd && <AddIntegrationMenu from="customize" />}
    />
  );
}
