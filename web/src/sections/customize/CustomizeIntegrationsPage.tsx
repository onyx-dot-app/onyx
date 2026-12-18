"use client";

import { useEffect, useMemo, useState } from "react";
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
import { sortByName } from "@/lib/customize/catalog";
import {
  integrationHref,
  customizeTabHref,
  setUpCatalogEntryHref,
} from "@/lib/customize/paths";
import { FROM_ONYX_PLACEMENT, placeItem } from "@/lib/customize/placement";
import {
  fromOnyxEntries,
  integrationSearchText,
} from "@/lib/customize/integrations";
import { canConnect } from "@/lib/integrations/connect";
import {
  catalogCreateRequest,
  catalogSignIn,
  useFinishIntegrationCreate,
} from "@/lib/integrations/create";
import {
  canSetUpCatalogEntry,
  parsePositiveId,
} from "@/lib/integrations/utils";
import { fetchErrorDetail } from "@/lib/fetcher";
import { chosenProducts } from "@/sections/integrations/CatalogProductPicker";
import { EMPTY_ACCESS_DRAFT } from "@/sections/integrations/IntegrationAccessSection";
import {
  useIntegrationCatalog,
  useMemberIntegrations,
} from "@/lib/integrations/hooks";
import { usePermissionAuthority } from "@/lib/permissions/hooks";
import { useUser } from "@/providers/UserProvider";
import { Permission } from "@/lib/types";
import AddIntegrationMenu from "@/sections/integrations/AddIntegrationMenu";
import AddIntegrationPage from "@/sections/integrations/AddIntegrationPage";
import {
  integrationLogo,
  catalogLogo,
} from "@/sections/integrations/integrationLogo";
import MemberReasonText from "@/sections/integrations/MemberReasonText";
import { useIntegrationDescription } from "@/lib/customize/hooks";
import CustomizeIntegrationPage from "@/sections/customize/CustomizeIntegrationPage";
import CustomizePanel from "@/sections/customize/CustomizePanel";
import { useListCrumb } from "@/sections/customize/useListCrumb";
import { IntegrationRowControl } from "@/sections/customize/IntegrationAccessControls";
import {
  CustomizeEmpty,
  CustomizeCatalog,
  useCatalogQuery,
  type PlacedCard,
} from "@/sections/customize/CustomizeList";
import { RowControl } from "@/sections/customize/PlacementRow";

/** The Integrations tab: Your integrations, From your organization and From
 * Onyx, the section pages (`?section=`), and in place of the list an
 * integration's page or the add pages, from the path. */
export default function CustomizeIntegrationsPage() {
  const t = useTranslations("customize.integrations");
  const locale = useLocale();
  const describe = useIntegrationDescription();
  const params = useParams<{ integrationId?: string }>();
  const pathname = usePathname();
  const openAdd = pathname.endsWith("/new");
  const selected = parsePositiveId(params.integrationId);
  const listCrumb = useListCrumb("integrations");
  const detailCopy = useTranslations("customize.detail");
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
  const catalogCopy = useTranslations("admin.integrations.catalog");
  const finishCreate = useFinishIntegrationCreate();
  const [connecting, setConnecting] = useState<string | null>(null);
  // A sign-in that continues in this tab returns to the list as it shows.
  const returnPath = locationKey(
    customizeTabHref("integrations"),
    useSearchParams()
  );
  const logos = useMemo(
    () =>
      new Map((catalog.data ?? []).map((entry) => [entry.key, entry] as const)),
    [catalog.data]
  );
  // Each integration with its place; a hidden one has none.
  const placed = useMemo(
    () =>
      sortByName(data ?? [], (integration) => integration.name, locale).flatMap(
        (integration) => {
          const placement = placeItem({ kind: "integration", integration });
          return placement ? [{ integration, placement }] : [];
        }
      ),
    [data, locale]
  );
  const entries = useMemo(
    () =>
      sortByName(
        fromOnyxEntries(catalog.data ?? [], data ?? []),
        (entry) => entry.name,
        locale
      ),
    [catalog.data, data, locale]
  );

  // An integration and the add pages are subpages in place of the list.
  if (selected !== null)
    return <CustomizeIntegrationPage key={selected} integrationId={selected} />;
  // A malformed id matches no integration.
  if (params.integrationId !== undefined)
    return (
      <CustomizePanel
        trail={[listCrumb]}
        title=""
        loading={false}
        error={false}
        notFound={detailCopy("notFoundMessage", { kind: "integration" })}
      />
    );
  if (openAdd) return canAdd ? <AddIntegrationPage /> : null;

  const integrationRows = placed.map(
    ({ integration, placement }): PlacedCard => {
      const entry =
        integration.catalog_key === null
          ? undefined
          : logos.get(integration.catalog_key);
      const id = String(integration.id);
      return {
        placement,
        searchText: integrationSearchText(integration, describe(integration)),
        card: {
          id,
          icon: entry ? catalogLogo(entry) : integrationLogo(integration),
          title: integration.name,
          // Where Connect cannot help, the row says why in place of what
          // the integration does.
          description:
            integration.access.state !== "connected" && !canConnect(integration)
              ? richNodes(<MemberReasonText access={integration.access} />)
              : describe(integration),
          href: integrationHref(integration.id),
          control: (
            <IntegrationRowControl
              id={id}
              integration={integration}
              placement={placement}
              returnPath={returnPath}
            />
          ),
        },
      };
    }
  );
  const entryRows = entries.map((entry): PlacedCard => {
    const id = `catalog:${entry.key}`;
    const href = setUpCatalogEntryHref(entry.key, "customize");
    // With no apps to choose, Connect sets up the user's own integration
    // and signs in from the click; the setup page asks for the rest.
    const signIn = catalogSignIn(entry);
    const chosen = chosenProducts(
      entry,
      new Set(entry.products.map((product) => product.key)),
      false
    );
    const oneStep =
      canSetUpCatalogEntry(entry, "customize") &&
      entry.products.length <= 1 &&
      chosen.size === entry.products.length;
    const connect = () => {
      setConnecting(entry.key);
      finishCreate({
        own: true,
        signIn,
        access: EMPTY_ACCESS_DRAFT,
        request: catalogCreateRequest(entry, {
          name: entry.name,
          description: entry.description,
          signIn,
          chosen,
        }),
      })
        .catch((error: unknown) =>
          toast.error(
            fetchErrorDetail(error) ??
              catalogCopy("createFailed", { name: entry.name })
          )
        )
        .finally(() => setConnecting(null));
    };
    return {
      placement: FROM_ONYX_PLACEMENT,
      searchText: `${entry.name}\n${entry.description}`,
      card: {
        id,
        icon: catalogLogo(entry),
        title: entry.name,
        description: entry.description,
        href,
        control: (
          <RowControl
            id={id}
            name={entry.name}
            verb="connect"
            placement={FROM_ONYX_PLACEMENT}
            onPrimary={oneStep ? connect : () => navigation.go(href)}
            disabled={connecting === entry.key}
          />
        ),
      },
    };
  });

  return (
    <CustomizeCatalog
      tab="integrations"
      query={query}
      onQueryChange={setQuery}
      rows={[...integrationRows, ...entryRows]}
      empty={placed.length === 0 && entries.length === 0}
      emptyState={
        <CustomizeEmpty
          illustration={SvgUnPlugged}
          title={t("empty.title")}
          description={
            canAdd ? t("empty.descriptionCanAdd") : t("empty.description")
          }
        />
      }
      // The catalog only adds From Onyx: while it loads or after it fails,
      // the integrations show without it.
      loading={isLoading}
      error={error ? t("loadFailed") : false}
      adminLink={canManage}
      controls={canAdd && <AddIntegrationMenu from="customize" />}
    />
  );
}
