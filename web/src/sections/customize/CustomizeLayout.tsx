"use client";

import type { IconFunctionComponent, RichStr } from "@opal/types";
import { ADMIN_ROUTES } from "@/lib/admin-routes";
import type { ReactNode } from "react";
import { useTranslations } from "next-intl";
import { InputTypeIn } from "@opal/components";
import {
  Section,
  SettingsLayouts,
  type SettingsTrailItem,
} from "@opal/layouts";
import { customizeTabHref, type CustomizeTab } from "@/lib/customize/paths";

interface CustomizeLayoutProps {
  tab: CustomizeTab;
  /** A section's own page (Show all): its title, under a trail back to the
   * tab. */
  sectionTitle?: string;
  /** The pages between the tab and `sectionTitle`, outermost first. */
  sectionTrail?: readonly SettingsTrailItem[];
  description?: string | RichStr;
  headerChildren?: ReactNode;
  /** With `onQueryChange`, the header has the search field. The admin pages
   * leave it out: their table has the search. */
  query?: string;
  onQueryChange?: (query: string) => void;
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
};

/** The page of a Customize tab, in Customize or in the admin panel. */
export default function CustomizeLayout({
  tab,
  sectionTitle,
  sectionTrail = [],
  description,
  headerChildren,
  query = "",
  onQueryChange,
  controls,
  loading = false,
  error = false,
  testId,
  children,
}: CustomizeLayoutProps) {
  const t = useTranslations("customize");
  return (
    <SettingsLayouts.Root
      width="lg"
      loading={loading}
      error={error}
      data-testid={testId}
    >
      <SettingsLayouts.Header
        {...(sectionTitle === undefined
          ? { icon: TAB_ICONS[tab], title: t(`tabs.${tab}`), description }
          : {
              trail: [
                { label: t(`tabs.${tab}`), href: customizeTabHref(tab) },
                ...sectionTrail,
              ],
              title: sectionTitle,
            })}
        stackActionsOnMobile
        actions={[
          onQueryChange && (
            <Section key="search" height="auto" basis={16}>
              <InputTypeIn
                icon="search"
                value={query}
                placeholder={t(`${tab}.search`)}
                aria-label={t(`${tab}.search`)}
                onChange={(event) => onQueryChange(event.target.value)}
              />
            </Section>
          ),
          <Section
            key="controls"
            flexDirection="row"
            alignItems="center"
            width="auto"
            height="auto"
            gap={2}
          >
            {controls}
          </Section>,
        ]}
      >
        {headerChildren}
      </SettingsLayouts.Header>
      <SettingsLayouts.Body paddingTop={onQueryChange ? 6 : 2}>
        {children}
      </SettingsLayouts.Body>
    </SettingsLayouts.Root>
  );
}
