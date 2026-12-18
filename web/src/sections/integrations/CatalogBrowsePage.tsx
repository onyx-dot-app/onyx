"use client";

import { useState } from "react";
import { useTranslations } from "next-intl";
import { Button, InputTypeIn, SelectButton } from "@opal/components";
import SvgNoResult from "@opal/illustrations/no-result";
import { Section } from "@opal/layouts";
import { setUpCatalogEntryHref } from "@/lib/customize/paths";
import {
  useAdminIntegrations,
  useIntegrationCatalog,
  useMemberIntegrations,
} from "@/lib/integrations/hooks";
import { canSetUpCatalogEntry } from "@/lib/integrations/utils";
import {
  CATALOG_CATEGORIES,
  type CatalogCategory,
} from "@/lib/integrations/types";
import CustomizePanel from "@/sections/customize/CustomizePanel";
import {
  CatalogCards,
  CustomizeEmpty,
} from "@/sections/customize/CustomizeList";
import { useListCrumb } from "@/sections/customize/useListCrumb";
import { catalogLogo } from "@/sections/integrations/integrationLogo";

interface CatalogBrowsePageProps {
  /** Admin lists the apps to set up for the organization; Customize lists
   * the apps that the user can set up as their own. */
  from: "admin" | "customize";
}

/** The apps of the Onyx catalog that the user can set up from the panel,
 * filtered by category and search. An app can be set up more than once. */
export default function CatalogBrowsePage({ from }: CatalogBrowsePageProps) {
  const t = useTranslations("admin.integrations");
  const connectionCopy = useTranslations("plugins.member.connection");
  const listCrumb = useListCrumb("integrations");
  const { data, error, isLoading } = useIntegrationCatalog();
  // The Added badges need the list of the panel, so the page waits for it:
  // the organization's integrations, or the ones that the user added.
  const own = from === "customize";
  const adminList = useAdminIntegrations(!own);
  const memberList = useMemberIntegrations(own);
  const list = own ? memberList : adminList;
  const added = new Set(
    own
      ? (memberList.data ?? [])
          .filter((integration) => integration.created_by_you)
          .map((integration) => integration.catalog_key)
      : (adminList.data ?? []).map((row) => row.catalog_key)
  );
  const [query, setQuery] = useState("");
  const [category, setCategory] = useState<CatalogCategory | null>(null);
  const search = query.trim().toLowerCase();
  const entries = (data ?? []).filter(
    (entry) =>
      canSetUpCatalogEntry(entry, from) &&
      (category ?? entry.category) === entry.category &&
      `${entry.name} ${entry.description}`.toLowerCase().includes(search)
  );

  return (
    <CustomizePanel
      trail={[listCrumb]}
      title={t("add.menu.browse")}
      description={t("add.menu.browseDescription")}
      loading={isLoading || list.isLoading}
      error={error || list.error ? t("catalog.loadFailed") : false}
    >
      <Section
        flexDirection="row"
        justifyContent="between"
        gap={2}
        height="auto"
        wrap
      >
        <Section flexDirection="row" width="auto" height="auto" gap={0.5} wrap>
          {[null, ...CATALOG_CATEGORIES].map((value) => (
            <SelectButton
              key={value ?? "all"}
              rounding="full"
              variant="select-heavy"
              state={value === category ? "selected" : "empty"}
              aria-pressed={value === category}
              onClick={() => setCategory(value)}
            >
              {t("catalog.category", { category: value ?? "all" })}
            </SelectButton>
          ))}
        </Section>
        <Section width="auto" height="auto" basis={16}>
          <InputTypeIn
            icon="search"
            aria-label={t("search")}
            placeholder={t("search")}
            value={query}
            onChange={(event) => setQuery(event.target.value)}
          />
        </Section>
      </Section>
      {entries.length === 0 && (
        <CustomizeEmpty
          illustration={SvgNoResult}
          title={t("empty.noResults")}
          description={t("empty.noResultsDescription")}
        />
      )}
      <CatalogCards
        items={entries.map((entry) => ({
          id: entry.key,
          icon: catalogLogo(entry),
          title: entry.name,
          description: entry.description,
          badge: added.has(entry.key) ? t("catalog.added") : undefined,
          href: setUpCatalogEntryHref(entry.key, from),
          control: (
            <Button
              prominence="secondary"
              // The user connects their own integration; an admin sets one
              // up for the organization.
              aria-label={
                own
                  ? connectionCopy("connect.ariaLabel", { name: entry.name })
                  : t("catalog.setUpLabel", { name: entry.name })
              }
              href={setUpCatalogEntryHref(entry.key, from)}
            >
              {own ? connectionCopy("connect.label") : t("catalog.setUp")}
            </Button>
          ),
        }))}
      />
    </CustomizePanel>
  );
}
