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
} from "@/lib/integrations/hooks";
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

/** The apps of the Onyx catalog, filtered by category and search. An app can be
 * set up more than once. */
export default function CatalogBrowsePage() {
  const t = useTranslations("admin.integrations");
  const listCrumb = useListCrumb("integrations");
  const { data, error, isLoading } = useIntegrationCatalog();
  // The Added badges need the admin list, so the page waits for it.
  const adminList = useAdminIntegrations();
  const added = new Set((adminList.data ?? []).map((row) => row.catalog_key));
  const [query, setQuery] = useState("");
  const [category, setCategory] = useState<CatalogCategory | null>(null);
  const search = query.trim().toLowerCase();
  const entries = (data ?? []).filter(
    (entry) =>
      entry.can_set_up &&
      (category ?? entry.category) === entry.category &&
      `${entry.name} ${entry.description}`.toLowerCase().includes(search)
  );

  return (
    <CustomizePanel
      trail={[listCrumb]}
      title={t("add.menu.browse")}
      description={t("add.menu.browseDescription")}
      loading={isLoading || adminList.isLoading}
      error={error || adminList.error ? t("catalog.loadFailed") : false}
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
          href: setUpCatalogEntryHref(entry.key),
          control: (
            <Button
              prominence="secondary"
              aria-label={t("catalog.setUpLabel", { name: entry.name })}
              href={setUpCatalogEntryHref(entry.key)}
            >
              {t("catalog.setUp")}
            </Button>
          ),
        }))}
      />
    </CustomizePanel>
  );
}
