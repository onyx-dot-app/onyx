"use client";

import { useTranslations } from "next-intl";
import { Button, Dropdown } from "@opal/components";
import { SvgBookOpen, SvgCodeFile, SvgPlus, SvgServer } from "@opal/icons";
import {
  addIntegrationHref,
  browseIntegrationCatalogHref,
} from "@/lib/customize/paths";
import { useIntegrationCatalog } from "@/lib/integrations/hooks";
import { canSetUpCatalogEntry } from "@/lib/integrations/utils";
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

/** The Add button of an integrations list: an MCP server or a custom API,
 * each on its own page. In Admin it also opens the directory of the catalog
 * apps that the user can set up; Customize lists those under From Onyx. */
export default function AddIntegrationMenu({
  from,
  inline = false,
}: AddIntegrationMenuProps) {
  const t = useTranslations("admin.integrations.add");
  const capTooltips = usePlaygroundCapTooltips();
  const { caps } = usePlaygroundCaps();
  const mcpAtCap = capReached(caps.mcp_servers);
  const apiAtCap = capReached(caps.custom_apis);
  const catalog = useIntegrationCatalog();
  const canBrowse =
    from === "admin" &&
    (catalog.data ?? []).some((entry) => canSetUpCatalogEntry(entry, from));
  const items = [
    ...(canBrowse
      ? [
          {
            id: "catalog",
            icon: SvgBookOpen,
            title: t("menu.browse"),
            description: t("menu.browseDescription"),
            href: browseIntegrationCatalogHref(from),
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
      href: addIntegrationHref({ kind: "mcp_server" }, from),
    },
    {
      id: "api",
      icon: SvgCodeFile,
      title: t("menu.customApi"),
      description: t("modal.api.description"),
      disabled: apiAtCap,
      tooltip: apiAtCap ? capTooltips.customApis : undefined,
      href: addIntegrationHref({ kind: "api" }, from),
    },
  ];
  if (inline)
    return items.map((item, index) => (
      <Button
        key={item.id}
        icon={item.icon}
        prominence={index === 0 ? "primary" : "secondary"}
        disabled={item.disabled}
        href={item.href}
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
