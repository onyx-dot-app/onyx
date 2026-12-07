import { useMemo } from "react";
import { useLocale, useTranslations } from "next-intl";
import { usePathname } from "@opal/navigation";
import useUserSkills from "@/hooks/useUserSkills";
import {
  CATALOG_ORDER,
  type CatalogGroup,
  type CatalogSourceGroup,
} from "@/lib/customize/catalog";
import type { CustomizePanel } from "@/lib/customize/paths";
import type {
  MarketplaceSummary,
  SkillMarketplace,
} from "@/lib/marketplaces/types";
import { memberPluginEntries, panelShowsSkill } from "@/lib/plugins/directory";
import { useUser } from "@/providers/UserProvider";

/** The panel that the current page sits in. */
export function usePanel(): CustomizePanel {
  return usePathname().startsWith("/admin") ? "admin" : "customize";
}

/** The plugins that a panel lists, from the user's skills. */
export function usePluginEntries(panel: CustomizePanel) {
  const locale = useLocale();
  const { user } = useUser();
  const skills = useUserSkills();
  const userEmail = user?.email ?? null;
  const entries = useMemo(
    () =>
      memberPluginEntries(
        (skills.data?.customs ?? []).filter(
          (skill) => skill.kind === "plugin" && panelShowsSkill(skill, panel)
        ),
        userEmail,
        locale
      ),
    [skills.data, panel, userEmail, locale]
  );
  return { skills, entries, userEmail };
}

/** A marketplace's name in Customize, with whether it is personal or the
 * company's: two marketplaces can have one name. */
export function useMarketplaceTitle() {
  const t = useTranslations("customize.catalog");
  return (
    marketplace:
      | Pick<SkillMarketplace, "name" | "personal">
      | Pick<MarketplaceSummary, "name" | "scope">
  ): string =>
    t("marketplace", {
      name: marketplace.name,
      scope:
        "scope" in marketplace
          ? marketplace.scope
          : marketplace.personal
            ? "personal"
            : "company",
    });
}

/** Makes the catalog sources of grouped items, in `CATALOG_ORDER`. Each
 * marketplace is its own source, sorted by title, in the "marketplace"
 * group's place. */
export function useCatalogSources() {
  const t = useTranslations("customize.catalog.groups");
  const marketplaceTitle = useMarketplaceTitle();
  const locale = useLocale();
  return function catalogSources<G extends CatalogSourceGroup, T>(
    grouped: Readonly<Record<G, readonly T[]>>,
    marketplaceOf: (item: T) => SkillMarketplace | null = () => null
  ): CatalogGroup<T>[] {
    const groups: Readonly<Partial<Record<CatalogSourceGroup, readonly T[]>>> =
      grouped;
    return CATALOG_ORDER.flatMap((group) => {
      const items = groups[group] ?? [];
      if (group !== "marketplace")
        return [{ key: group, title: t(group), items: [...items] }];
      const sources = new Map<string, CatalogGroup<T>>();
      for (const item of items) {
        const marketplace = marketplaceOf(item);
        const key = marketplace ? `marketplace:${marketplace.id}` : group;
        const source = sources.get(key) ?? {
          key,
          title: marketplace ? marketplaceTitle(marketplace) : t(group),
          items: [],
        };
        source.items.push(item);
        sources.set(key, source);
      }
      return [...sources.values()].sort((a, b) =>
        a.title.localeCompare(b.title, locale, { sensitivity: "base" })
      );
    });
  };
}
