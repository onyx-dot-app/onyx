"use client";

import type { IconFunctionComponent, RichStr } from "@opal/types";
import type { ReactNode } from "react";
import { useTranslations } from "next-intl";
import { useSearchableGrid } from "@opal/hooks";
import { SvgBlocks, SvgLink, SvgPlug } from "@opal/icons";
import { Section, SettingsLayouts } from "@opal/layouts";
import type { CustomizeTab } from "@/lib/customize/paths";
import { GridSearchInput } from "@/lib/common/components";

export const CUSTOMIZE_TAB_ICONS = {
  skills: SvgBlocks,
  integrations: SvgLink,
  plugins: SvgPlug,
} satisfies Record<CustomizeTab, IconFunctionComponent>;

interface CustomizeLayoutProps {
  tab: CustomizeTab;
  description?: string | RichStr;
  /** With `onQueryChange`, the search field is under the title. The admin
   * pages leave it out: their table has the search. */
  query?: string;
  onQueryChange?: (query: string) => void;
  /** To the right of the search field, at their own width. */
  filters?: ReactNode;
  controls?: ReactNode;
  loading?: boolean;
  error?: string | false;
  testId?: string;
  children: ReactNode;
}

/** The page of a Customize tab, in Customize or in the admin panel. With the
 * search, the field takes focus, and the arrow keys move between the items
 * (`data-customize-item`) and back to the field. */
export default function CustomizeLayout({
  tab,
  description,
  query = "",
  onQueryChange,
  filters,
  controls,
  loading = false,
  error = false,
  testId,
  children,
}: CustomizeLayoutProps) {
  const t = useTranslations("customize");
  const search = useSearchableGrid({
    query,
    setQuery: (next) => onQueryChange?.(next),
    itemSelector: "[data-customize-item]",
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
        icon={CUSTOMIZE_TAB_ICONS[tab]}
        title={t(`tabs.${tab}`)}
        description={description}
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
            {controls}
          </Section>,
        ]}
      >
        {onQueryChange && (
          <Section
            flexDirection="row"
            alignItems="center"
            height="auto"
            gap={2}
          >
            <Section height="auto" grow={1}>
              <GridSearchInput
                search={search}
                value={query}
                onChange={onQueryChange}
                item={t(`${tab}.searchItem`)}
              />
            </Section>
            {filters && (
              <Section width="fit" height="auto" shrink={false}>
                {filters}
              </Section>
            )}
          </Section>
        )}
      </SettingsLayouts.Header>
      <SettingsLayouts.Body paddingTop={onQueryChange ? 6 : 2}>
        <Section
          ref={onQueryChange ? gridRef : undefined}
          gap={8}
          alignItems="stretch"
          height="fit"
        >
          {children}
        </Section>
      </SettingsLayouts.Body>
    </SettingsLayouts.Root>
  );
}
