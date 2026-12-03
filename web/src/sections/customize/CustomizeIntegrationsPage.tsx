"use client";

import { useState } from "react";
import { useLocale, useTranslations } from "next-intl";
import { Button } from "@opal/components";
import { SvgPlug, SvgSettings } from "@opal/icons";
import { SvgUnPlugged } from "@opal/illustrations";
import SvgNoResult from "@opal/illustrations/no-result";
import {
  useNavigation,
  useParams,
  usePathname,
  useSearchParams,
} from "@opal/navigation";
import { ADMIN_ROUTES } from "@/lib/admin-routes";
import { groupIntegrations } from "@/lib/customize/integrations";
import {
  addIntegrationHref,
  customizeTabHref,
  integrationHref,
} from "@/lib/customize/paths";
import { setIntegrationEnabled } from "@/lib/integrations/svc";
import { connectAction } from "@/lib/integrations/connect";
import { useMemberIntegrations } from "@/lib/integrations/hooks";
import { MemberIntegration } from "@/lib/integrations/types";
import { usePermissionAuthority } from "@/lib/permissions/hooks";
import { Permission } from "@/lib/types";
import AddIntegrationMenu from "@/sections/integrations/AddIntegrationMenu";
import AddIntegrationForm, {
  parseAddIntegrationStart,
} from "@/sections/integrations/AddIntegrationForm";
import { integrationLogo } from "@/sections/integrations/integrationLogo";
import { useIntegrationCatalog } from "@/sections/integrations/useIntegrationCatalog";
import CustomizeIntegrationPage from "@/sections/customize/CustomizeIntegrationPage";
import { useListCrumb } from "@/sections/customize/useListCrumb";
import CustomizePanel from "@/sections/customize/CustomizePanel";
import { useIntegrationChange } from "@/sections/customize/IntegrationAccessControls";
import {
  CustomizeCatalog,
  CustomizeEmpty,
  type CatalogCard,
  type CatalogGroup,
} from "@/sections/customize/CustomizeList";

export default function CustomizeIntegrationsPage() {
  const t = useTranslations("customize.integrations");
  const tabCopy = useTranslations("customize.tabs");
  const locale = useLocale();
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
  const [query, setQuery] = useState("");
  const catalogCopy = useTranslations("customize.integrations.catalog");
  const rowCopy = useTranslations("customize.integrations.row.status");
  const subtitle = useTranslations("customize.skills");
  const groupTitle = useCatalogGroupTitle();
  const kindLabel = useTranslations("customize.integrations.kind");
  const pageCopy = useTranslations("customize.integrationPage");
  const change = useIntegrationChange();

  function open(integrationId: number) {
    navigation.go(integrationHref(integrationId));
  }

  const integrations = data ?? [];
  const all = groupIntegrations(integrations, "", locale);
  const matches = groupIntegrations(integrations, query, locale);
  const catalog = useIntegrationCatalog(canAdd);
  const presets = catalog.items;
  const search = query.trim().toLocaleLowerCase(locale);
  const presetMatches = presets.filter((item) =>
    item.name.toLocaleLowerCase(locale).includes(search)
  );

  // `/new` opens the add form: filled from a link, a custom API, one catalog
  // app, or an MCP server.
  const searchParams = useSearchParams();
  const listCrumb = useListCrumb("integrations");
  const addStart = openAdd
    ? parseAddIntegrationStart(
        searchParams,
        (id) => presets.find((item) => item.id === id)?.preset
      )
    : null;
  const toList = () => navigation.go(customizeTabHref("integrations"));

  // An integration and the add form are subpages; the installed ones are in
  // the sidebar, so the page itself is the catalog.
  if (Number.isInteger(selected) && selected > 0)
    return <CustomizeIntegrationPage key={selected} integrationId={selected} />;
  if (openAdd)
    return addStart ? (
      <AddIntegrationForm
        key={searchParams.toString()}
        from="customize"
        start={addStart}
        onClose={toList}
        page={{ trail: [listCrumb], icon: SvgPlug }}
      />
    ) : (
      // A link to a preset that is added or gone.
      <CustomizePanel
        trail={[listCrumb]}
        icon={SvgPlug}
        title={pageCopy("title")}
        loading={catalog.loading}
        error={pageCopy("loadFailed")}
      />
    );

  const card = (integration: MemberIntegration): CatalogCard => ({
    id: String(integration.id),
    icon: integrationLogo(integration),
    title: integration.name,
    description: kindLabel(integration.shape),
    label: t("open", { name: integration.name }),
    onOpen: () => open(integration.id),
  });
  const kinds = [...new Set(matches.on.map((item) => kindLabel(item.shape)))];
  const installed: CatalogGroup[] = kinds.sort().map((title) => ({
    title,
    items: matches.on
      .filter((item) => kindLabel(item.shape) === title)
      .map(card),
  }));
  const available: CatalogGroup[] = CATALOG_GROUPS.map((group) => ({
    title: groupTitle(group),
    items:
      group === "onyx"
        ? presetMatches.map((item) => ({
            id: item.id,
            icon: item.icon,
            title: item.name,
            description: kindLabel("preset"),
            label: catalogCopy("add", { name: item.name }),
            onOpen: () =>
              navigation.go(
                addIntegrationHref({ kind: "preset", id: item.id })
              ),
            add: { label: catalogCopy("add", { name: item.name }) },
          }))
        : matches.available
            .filter((integration) => catalogGroup(integration) === group)
            .map((integration) => ({
              ...card(integration),
              description: description(integration),
              // One that needs a sign-in opens its page to connect.
              add: {
                label: catalogCopy("add", { name: integration.name }),
                disabled: change.busy,
                onClick:
                  connectAction(integration) === null
                    ? () =>
                        void change.run(async () => {
                          await setIntegrationEnabled(integration.id, true);
                        })
                    : undefined,
              },
            })),
  }));

  // An integration and the add form are subpages; the installed ones are in
  // the sidebar, so the page itself is the catalog.
  return (
    <CustomizeCatalog
      tab="integrations"
      query={query}
      onQueryChange={setQuery}
      available={available}
      installed={installed}
      loading={isLoading || catalog.loading}
      error={error || catalog.failed ? t("loadFailed") : false}
      controls={
        canAdd && (
          <>
            <Button
              prominence="tertiary"
              icon={SvgSettings}
              aria-label={t("adminSettings")}
              tooltip={t("adminSettings")}
              {...navigation.linkTo(ADMIN_ROUTES.INTEGRATIONS.path)}
            />
            <AddIntegrationMenu from="customize" />
          </>
        )
      }
      empty={
        all.available.length === 0 && presets.length === 0 ? (
          <CustomizeEmpty
            illustration={SvgUnPlugged}
            title={t("empty.title")}
            description={
              canAdd ? t("empty.descriptionCanAdd") : t("empty.description")
            }
          />
        ) : (
          <CustomizeEmpty
            illustration={SvgNoResult}
            title={t("noMatches.title")}
            description={t("noMatches.description")}
            action={
              <Button prominence="secondary" onClick={() => setQuery("")}>
                {t("noMatches.clear")}
              </Button>
            }
          />
        )
      }
    />
  );

  function description(integration: MemberIntegration): string {
    const kind = kindLabel(integration.shape);
    const owner = integration.access.owner_email;
    const note =
      integration.status.state === "not_set_up"
        ? rowCopy("notSetUp")
        : owner &&
            !integration.access.is_owner &&
            !integration.access.shared_with_everyone
          ? catalogCopy("source.shared", { owner })
          : null;
    return note
      ? subtitle("subtitle", { source: kind, description: note })
      : kind;
  }
}

// Organization-wide and shared integrations are both "Shared with you".
const CATALOG_GROUPS = ["shared", "mine", "onyx"] as const;
type CatalogGroupKey = (typeof CATALOG_GROUPS)[number];

/** Where an integration the user can add comes from, as the skill and
 * plugin catalogs group theirs. */
function catalogGroup(integration: MemberIntegration): CatalogGroupKey {
  const { shared_with_everyone, owner_email, is_owner } = integration.access;
  return is_owner && !shared_with_everyone && owner_email ? "mine" : "shared";
}

function useCatalogGroupTitle(): (group: CatalogGroupKey) => string {
  const skillGroups = useTranslations("customize.skills.groups");
  const t = useTranslations("customize.integrations.catalog");
  return (group) => (group === "onyx" ? t("groups.onyx") : skillGroups(group));
}
