"use client";

import type { ReactNode } from "react";
import { useTranslations } from "next-intl";
import { Button } from "@opal/components";
import type { UseSearchableGridReturn } from "@opal/hooks";
import { SvgOnyxOctagon, SvgPlus } from "@opal/icons";
import { Section, SettingsLayouts } from "@opal/layouts";
import { useNavigation } from "@opal/navigation";
import { GridSearchInput } from "@/lib/common/components";
import { hasPermission } from "@/lib/permissions/utils";
import { Permission } from "@/lib/types";
import { useUser } from "@/providers/UserProvider";

const NEW_AGENT_BUTTON_ARIA_LABEL = "AgentsPage/new-agent-button";

interface AgentsCatalogHeaderProps {
  /** From `useSearchableGrid`, which also gives the list its `gridRef`. */
  search: UseSearchableGridReturn;
  query: string;
  onQueryChange: (query: string) => void;
  /** At the end of the search field. */
  filterButton: ReactNode;
}

/** The header of the agents catalog. The page and its loading state render
 * it, so the loading state shows the same buttons as the page. */
export default function AgentsCatalogHeader({
  search,
  query,
  onQueryChange,
  filterButton,
}: AgentsCatalogHeaderProps) {
  const t = useTranslations("agents");
  const navigation = useNavigation();
  const { permissions } = useUser();
  const canCreateAgent = hasPermission(permissions, Permission.ADD_AGENTS);
  return (
    <SettingsLayouts.Header
      icon={SvgOnyxOctagon}
      title={t("navigation.header.title")}
      stackActionsOnMobile
      actions={[
        <Button
          key="primary"
          {...(canCreateAgent ? navigation.linkTo("/app/agents/create") : {})}
          icon={SvgPlus}
          aria-label={NEW_AGENT_BUTTON_ARIA_LABEL}
          disabled={!canCreateAgent}
          tooltip={
            !canCreateAgent
              ? t("navigation.newAgent.noPermission.tooltip")
              : undefined
          }
        >
          {t("navigation.newAgent.label")}
        </Button>,
      ]}
    >
      <Section flexDirection="row" alignItems="center" height="auto" gap={2}>
        <GridSearchInput
          search={search}
          value={query}
          onChange={onQueryChange}
          item={t("navigation.empty.item")}
          label={t("navigation.search.placeholder")}
        />
        {filterButton}
      </Section>
    </SettingsLayouts.Header>
  );
}
