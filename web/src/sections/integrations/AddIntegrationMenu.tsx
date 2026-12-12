"use client";

import { useTranslations } from "next-intl";
import { Button, Dropdown } from "@opal/components";
import { SvgBookOpen, SvgCodeFile, SvgPlus, SvgServer } from "@opal/icons";
import { useNavigation } from "@opal/navigation";
import {
  addIntegrationHref,
  browseIntegrationCatalogHref,
} from "@/lib/customize/paths";
import { capReached } from "@/lib/playground/caps";
import {
  usePlaygroundCapTooltips,
  usePlaygroundCaps,
} from "@/lib/playground/hooks";

interface AddIntegrationMenuProps {
  from: "admin" | "customize";
  /** Each choice as its own button, as an empty state shows them. */
  inline?: boolean;
}

/** The Add button of an integrations list: the apps of the catalog (admin
 * only), an MCP server or a custom API, each on its own page. */
export default function AddIntegrationMenu({
  from,
  inline = false,
}: AddIntegrationMenuProps) {
  const t = useTranslations("admin.integrations.add");
  const capTooltips = usePlaygroundCapTooltips();
  const { caps } = usePlaygroundCaps();
  const mcpAtCap = capReached(caps.mcp_servers);
  const apiAtCap = capReached(caps.custom_apis);
  const navigation = useNavigation();

  const go = (start: Parameters<typeof addIntegrationHref>[0]) =>
    navigation.go(addIntegrationHref(start, from));

  const items = [
    ...(from === "admin"
      ? [
          {
            id: "catalog",
            icon: SvgBookOpen,
            title: t("menu.browse"),
            description: t("menu.browseDescription"),
            onSelect: () => navigation.go(browseIntegrationCatalogHref()),
          },
        ]
      : []),
    {
      id: "mcp_server",
      icon: SvgServer,
      title: t("menu.mcpServer"),
      description: t("modal.mcp_server.description"),
      disabled: mcpAtCap,
      tooltip: mcpAtCap ? capTooltips.mcpServers : undefined,
      onSelect: () => go({ kind: "mcp_server" }),
    },
    {
      id: "api",
      icon: SvgCodeFile,
      title: t("menu.customApi"),
      description: t("modal.api.description"),
      disabled: apiAtCap,
      tooltip: apiAtCap ? capTooltips.customApis : undefined,
      onSelect: () => go({ kind: "api" }),
    },
  ];
  if (inline)
    return items.map((item, index) => (
      <Button
        key={item.id}
        icon={item.icon}
        prominence={index === 0 ? "primary" : "secondary"}
        disabled={item.disabled}
        onClick={item.onSelect}
      >
        {item.title}
      </Button>
    ));

  return (
    <Dropdown align="end" width={80}>
      <Dropdown.Trigger asChild>
        <Button icon={SvgPlus}>{t("label")}</Button>
      </Dropdown.Trigger>
      <Dropdown.Data
        label={t("label")}
        items={items.map((item) => ({ kind: "action" as const, ...item }))}
      />
    </Dropdown>
  );
}
