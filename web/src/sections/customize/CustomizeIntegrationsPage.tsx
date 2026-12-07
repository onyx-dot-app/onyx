"use client";

import { useMemo, useState } from "react";
import { useLocale, useTranslations } from "next-intl";
import { Text } from "@opal/components";
import { SvgUnPlugged } from "@opal/illustrations";
import { useNavigation, useParams, usePathname } from "@opal/navigation";
import { searchItems } from "@/lib/customize/catalog";
import {
  groupIntegrations,
  integrationSearchText,
} from "@/lib/customize/integrations";
import { addIntegrationHref, integrationHref } from "@/lib/customize/paths";
import { setIntegrationEnabled } from "@/lib/integrations/svc";
import { connectAction } from "@/lib/integrations/connect";
import { useMemberIntegrations } from "@/lib/integrations/hooks";
import { MemberIntegration } from "@/lib/integrations/types";
import { usePermissionAuthority } from "@/lib/permissions/hooks";
import { Permission } from "@/lib/types";
import AddIntegrationMenu from "@/sections/integrations/AddIntegrationMenu";
import AddIntegrationPage from "@/sections/integrations/AddIntegrationPage";
import { integrationLogo } from "@/sections/integrations/integrationLogo";
import { useIntegrationCatalog } from "@/sections/integrations/useIntegrationCatalog";
import CustomizeIntegrationPage from "@/sections/customize/CustomizeIntegrationPage";
import { useIntegrationChange } from "@/sections/customize/IntegrationAccessControls";
import {
  CustomizeCatalog,
  CustomizeEmpty,
  type CatalogCard,
  type CatalogGroup,
} from "@/sections/customize/CustomizeList";

export default function CustomizeIntegrationsPage() {
  const t = useTranslations("customize.integrations");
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
  const skillCopy = useTranslations("customize.skills");
  const kindLabel = useTranslations("customize.integrations.kind");
  const change = useIntegrationChange();

  // Grouped only when the list changes; the search filters the groups.
  const groups = useMemo(
    () => groupIntegrations(data ?? [], locale),
    [data, locale]
  );
  const installedMatches = searchItems(
    groups.on,
    query,
    locale,
    integrationSearchText
  );
  const availableMatches = searchItems(
    groups.available,
    query,
    locale,
    integrationSearchText
  );
  const catalog = useIntegrationCatalog(canAdd);
  const presets = catalog.items;
  const search = query.trim().toLocaleLowerCase(locale);
  const presetMatches = presets.filter((item) =>
    item.name.toLocaleLowerCase(locale).includes(search)
  );

  // An integration and the add form are subpages; the installed ones are in
  // the sidebar, so the page itself is the catalog.
  if (Number.isInteger(selected) && selected > 0)
    return <CustomizeIntegrationPage key={selected} integrationId={selected} />;
  if (openAdd) return <AddIntegrationPage />;

  const card = (integration: MemberIntegration): CatalogCard => ({
    id: String(integration.id),
    icon: integrationLogo(integration),
    title: integration.name,
    description: kindLabel(integration.shape),
    label: t("open", { name: integration.name }),
    onOpen: () => navigation.go(integrationHref(integration.id)),
  });
  const kinds = [
    ...new Set(installedMatches.map((item) => kindLabel(item.shape))),
  ];
  const installed: CatalogGroup[] = kinds.sort().map((title) => ({
    title,
    items: installedMatches
      .filter((item) => kindLabel(item.shape) === title)
      .map(card),
  }));
  const available: CatalogGroup[] = CATALOG_GROUPS.map((group) => ({
    title:
      group === "onyx"
        ? catalogCopy("groups.onyx")
        : skillCopy(`groups.${group}`),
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
        : availableMatches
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
                        void change.run(() =>
                          setIntegrationEnabled(integration.id, true)
                        )
                    : undefined,
              },
            })),
  }));

  return (
    <CustomizeCatalog
      tab="integrations"
      query={query}
      onQueryChange={setQuery}
      available={available}
      installed={installed}
      installedTotal={groups.on.length}
      loading={isLoading || catalog.loading}
      error={error || catalog.failed ? t("loadFailed") : false}
      adminLink={canAdd}
      controls={canAdd && <AddIntegrationMenu from="customize" />}
      empty={
        groups.on.length === 0 ? (
          <CustomizeEmpty
            illustration={SvgUnPlugged}
            title={t("empty.title")}
            description={
              canAdd ? t("empty.descriptionCanAdd") : t("empty.description")
            }
          />
        ) : (
          <Text as="p" font="main-ui-body" color="text-03">
            {t("available.none")}
          </Text>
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
      ? skillCopy("subtitle", { source: kind, description: note })
      : kind;
  }
}

// Organization-wide and shared integrations are both "Shared with you".
const CATALOG_GROUPS = ["shared", "mine", "onyx"] as const;

function catalogGroup(integration: MemberIntegration): "shared" | "mine" {
  const { shared_with_everyone, owner_email, is_owner } = integration.access;
  return is_owner && !shared_with_everyone && owner_email ? "mine" : "shared";
}
