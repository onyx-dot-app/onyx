"use client";

import { useTranslations } from "next-intl";
import { Button, Dropdown } from "@opal/components";
import { SvgCodeFile, SvgPlus, SvgServer } from "@opal/icons";
import { useNavigation } from "@opal/navigation";
import { addIntegrationHref } from "@/lib/customize/paths";

interface AddIntegrationMenuProps {
  from: "admin" | "customize";
}

/** The Add button of an integrations list: MCP server or custom API, each
 * on its add page. */
export default function AddIntegrationMenu({ from }: AddIntegrationMenuProps) {
  const t = useTranslations("admin.integrations.add");
  const navigation = useNavigation();

  function pick(start: { kind: "mcp_server" } | { kind: "api" }) {
    navigation.go(addIntegrationHref(start, from));
  }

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
            onSelect: () => pick({ kind: "mcp_server" }),
          },
          {
            kind: "action",
            id: "api",
            icon: SvgCodeFile,
            title: t("menu.customApi"),
            onSelect: () => pick({ kind: "api" }),
          },
        ]}
      />
    </Dropdown>
  );
}
