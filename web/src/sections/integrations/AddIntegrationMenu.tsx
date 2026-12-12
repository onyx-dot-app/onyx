"use client";

import { useTranslations } from "next-intl";
import {
  Button,
  Dropdown,
  type DropdownMenuItem,
  type DropdownViews,
} from "@opal/components";
import {
  SvgChevronLeft,
  SvgCodeFile,
  SvgBookOpen,
  SvgPlus,
  SvgServer,
} from "@opal/icons";
import { useNavigation } from "@opal/navigation";
import { addIntegrationHref } from "@/lib/customize/paths";
import { capReached } from "@/lib/playground/caps";
import {
  usePlaygroundCapTooltips,
  usePlaygroundCaps,
} from "@/lib/playground/hooks";
import { useIntegrationCatalog } from "@/sections/integrations/useIntegrationCatalog";

interface AddIntegrationMenuProps {
  from: "admin" | "customize";
}

/** The Add button of an integrations list: MCP server, custom API or a
 * catalog app that is not added yet, each on its add page. */
export default function AddIntegrationMenu({ from }: AddIntegrationMenuProps) {
  const t = useTranslations("admin.integrations.add");
  const capTooltips = usePlaygroundCapTooltips();
  const { caps } = usePlaygroundCaps();
  const mcpAtCap = capReached(caps.mcp_servers);
  const apiAtCap = capReached(caps.custom_apis);
  const navigation = useNavigation();
  const catalog = useIntegrationCatalog(true);

  const go = (start: Parameters<typeof addIntegrationHref>[0]) =>
    navigation.go(addIntegrationHref(start, from));

  return (
    <Dropdown align="end" width={60}>
      <Dropdown.Trigger asChild>
        <Button icon={SvgPlus}>{t("label")}</Button>
      </Dropdown.Trigger>
      <Dropdown.Data
        label={t("label")}
        items={[
          {
            kind: "action",
            id: "mcp_server",
            icon: SvgServer,
            title: t("menu.mcpServer"),
            disabled: mcpAtCap,
            tooltip: mcpAtCap ? capTooltips.mcpServers : undefined,
            onSelect: () => go({ kind: "mcp_server" }),
          },
          {
            kind: "action",
            id: "api",
            icon: SvgCodeFile,
            title: t("menu.customApi"),
            disabled: apiAtCap,
            tooltip: apiAtCap ? capTooltips.customApis : undefined,
            onSelect: () => go({ kind: "api" }),
          },
          ...(catalog.items.length > 0
            ? [
                {
                  kind: "action" as const,
                  id: "catalog",
                  icon: SvgBookOpen,
                  title: t("menu.fromCatalog"),
                  onSelect: (views: DropdownViews) => views.push("catalog"),
                },
              ]
            : []),
        ]}
        views={{
          catalog: {
            search: { placeholder: t("menu.searchCatalog") },
            items: [
              {
                kind: "action",
                id: "back",
                pinned: true,
                icon: SvgChevronLeft,
                title: t("menu.fromCatalog"),
                onSelect: (views) => views.pop(),
              },
              ...catalog.items.map(
                (item): DropdownMenuItem => ({
                  kind: "action",
                  id: `preset-${item.id}`,
                  icon: item.icon,
                  title: item.name,
                  onSelect: () => go({ kind: "preset", id: item.id }),
                })
              ),
            ],
          },
        }}
      />
    </Dropdown>
  );
}
