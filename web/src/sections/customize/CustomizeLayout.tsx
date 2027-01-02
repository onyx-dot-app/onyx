"use client";

import type { IconFunctionComponent, RichStr } from "@opal/types";
import { ADMIN_ROUTES } from "@/lib/admin-routes";
import type { ReactNode } from "react";
import { useTranslations } from "next-intl";
import { Button } from "@opal/components";
import { useSearchableGrid } from "@opal/hooks";
import { SvgExternalLink } from "@opal/icons";
import { useNavigation } from "@opal/navigation";
import {
  Section,
  SettingsLayouts,
  type SettingsTrailItem,
} from "@opal/layouts";
import { GridSearchInput } from "@/lib/common/components";
import { customizeTabHref, type CustomizeTab } from "@/lib/customize/paths";

interface CustomizeLayoutProps {
  tab: CustomizeTab;
  /** A section's own page (Show all): its title, under a trail back to the
   * tab. */
  sectionTitle?: string;
  /** The pages between the tab and `sectionTitle`, outermost first. */
  sectionTrail?: readonly SettingsTrailItem[];
  headerChildren?: ReactNode;
  /** With `onQueryChange`, the header has the search field under its title.
   * The admin pages leave it out: their table has the search. */
  query?: string;
  onQueryChange?: (query: string) => void;
  /** Before the controls, Manage opens the tab's admin page. */
  adminLink?: boolean;
  controls?: ReactNode;
  loading?: boolean;
  error?: string | false;
  testId?: string;
  children: ReactNode;
}

const TAB_ICONS: Record<CustomizeTab, IconFunctionComponent> = {
  skills: ADMIN_ROUTES.SKILLS.icon,
  integrations: ADMIN_ROUTES.INTEGRATIONS.icon,
  plugins: ADMIN_ROUTES.PLUGINS.icon,
  agents: ADMIN_ROUTES.AGENTS.icon,
};

/** Selects the items of a Customize list that the arrow keys move between:
 * a catalog card's link, or a list row. */
export const CUSTOMIZE_ITEM_SELECTOR = "[data-customize-item]";

function ignoreQuery() {}

/** The page of a Customize tab, in Customize or in the admin panel. */
export default function CustomizeLayout({
  tab,
  sectionTitle,
  sectionTrail = [],
  headerChildren,
  query = "",
  onQueryChange,
  adminLink = false,
  controls,
  loading = false,
  error = false,
  testId,
  children,
}: CustomizeLayoutProps) {
  const t = useTranslations("customize");
  const navigation = useNavigation();
  const search = useSearchableGrid({
    query,
    setQuery: onQueryChange ?? ignoreQuery,
    itemSelector: CUSTOMIZE_ITEM_SELECTOR,
  });
  const { gridRef } = search;
  return (
    <SettingsLayouts.Root
      width="lg"
      loading={loading}
      error={error}
      data-testid={testId}
    >
      <SettingsLayouts.Header
        {...(sectionTitle === undefined
          ? {
              icon: TAB_ICONS[tab],
              title: t(`tabs.${tab}`),
              // One description per tab, in Customize and in the admin panel.
              description: t(`${tab}.description`),
            }
          : {
              trail: [
                { label: t(`tabs.${tab}`), href: customizeTabHref(tab) },
                ...sectionTrail,
              ],
              title: sectionTitle,
            })}
        stackActionsOnMobile
        actions={[
          <Section
            key="controls"
            flexDirection="row"
            alignItems="center"
            width="auto"
            height="auto"
            gap={2}
          >
            {adminLink && (
              <Button
                prominence="secondary"
                icon={SvgExternalLink}
                aria-label={t(`${tab}.adminSettings`)}
                tooltip={t(`${tab}.adminSettings`)}
                {...navigation.linkTo(`/admin/${tab}` as const)}
              >
                {t("manage")}
              </Button>
            )}
            {controls}
          </Section>,
        ]}
      >
        {onQueryChange && (
          <GridSearchInput
            search={search}
            value={query}
            onChange={onQueryChange}
            item={t(`${tab}.item`)}
            label={t(`${tab}.search`)}
          />
        )}
        {headerChildren}
      </SettingsLayouts.Header>
      <SettingsLayouts.Body paddingTop={onQueryChange ? 6 : 2}>
        {/* The arrow keys move between the items in here. It has a box, so
            the pointer reaches it and ends keyboard mode. */}
        <Section
          // Only a page with the search field has key navigation. On an
          // admin page the keyboard mode would come from the table's own
          // search and stop the pointer.
          ref={onQueryChange ? gridRef : undefined}
          gap={8}
          alignItems="stretch"
          height="auto"
        >
          {children}
        </Section>
      </SettingsLayouts.Body>
    </SettingsLayouts.Root>
  );
}
