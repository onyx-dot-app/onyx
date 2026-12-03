"use client";

import type { IconFunctionComponent, RichStr } from "@opal/types";
import type { ReactNode } from "react";
import { useTranslations } from "next-intl";
import { InputTypeIn } from "@opal/components";
import { Section, SettingsLayouts } from "@opal/layouts";
import type { CustomizeTab } from "@/lib/customize/paths";

interface CustomizeLayoutProps {
  tab: CustomizeTab;
  description?: string | RichStr;
  headerChildren?: ReactNode;
  /** With `onQueryChange`, the header has the search field. The admin pages
   * leave it out: their table has the search. */
  query?: string;
  onQueryChange?: (query: string) => void;
  controls?: ReactNode;
  /** The page icon above the title, as on the other admin pages. */
  icon?: IconFunctionComponent;
  loading?: boolean;
  error?: string | false;
  testId?: string;
  children: ReactNode;
}

/** The page of a Customize tab, in Customize or in the admin panel. */
export default function CustomizeLayout({
  tab,
  description,
  headerChildren,
  query = "",
  onQueryChange,
  controls,
  icon,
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
        icon={icon}
        title={t(`tabs.${tab}`)}
        description={description}
        stackActionsOnMobile
        actions={[
          ...(onQueryChange
            ? [
                <Section key="search" height="auto" basis={16}>
                  <InputTypeIn
                    icon="search"
                    value={query}
                    placeholder={t("search")}
                    aria-label={t("search")}
                    onChange={(event) => onQueryChange(event.target.value)}
                  />
                </Section>,
              ]
            : []),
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
