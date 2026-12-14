"use client";

import { useTranslations } from "next-intl";
import { Button, Dropdown } from "@opal/components";
import { SvgCodeFile, SvgPlus, SvgServer } from "@opal/icons";
import { useNavigation } from "@opal/navigation";
import { addIntegrationHref } from "@/lib/customize/paths";
import { capReached } from "@/lib/playground/caps";
import {
  usePlaygroundCapTooltips,
  usePlaygroundCaps,
} from "@/lib/playground/hooks";

interface AddIntegrationMenuProps {
  from: "admin" | "customize";
}

/** The Add button of an integrations list: an MCP server or a custom API,
 * each on its add page. The apps of the catalog show in the list itself. */
export default function AddIntegrationMenu({ from }: AddIntegrationMenuProps) {
  const t = useTranslations("admin.integrations.add");
  const capTooltips = usePlaygroundCapTooltips();
  const { caps } = usePlaygroundCaps();
  const mcpAtCap = capReached(caps.mcp_servers);
  const apiAtCap = capReached(caps.custom_apis);
  const navigation = useNavigation();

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
        ]}
      />
    </Dropdown>
  );
}
