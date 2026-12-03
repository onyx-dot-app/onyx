"use client";

import { useTranslations } from "next-intl";
import {
  Button,
  Dropdown,
  type DropdownMenuItem,
  type DropdownView,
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
import { useIntegrationCatalog } from "@/sections/integrations/useIntegrationCatalog";

interface AddIntegrationMenuProps {
  from: "admin" | "customize";
}

/** The Add button of an integrations list: MCP server, custom API or a
 * catalog app that is not added yet, each on its add page. */
export default function AddIntegrationMenu({ from }: AddIntegrationMenuProps) {
  const t = useTranslations("admin.integrations.add");
  const navigation = useNavigation();
  const catalog = useIntegrationCatalog(true);

  function pick(
    start:
      | { kind: "mcp_server" }
      | { kind: "api" }
      | { kind: "preset"; id: string }
  ) {
    navigation.go(addIntegrationHref(start, from));
  }

  const catalogView: DropdownView = {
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
          onSelect: () => pick({ kind: "preset", id: item.id }),
        })
      ),
    ],
  };

  const catalogRow: DropdownMenuItem[] =
    catalog.items.length > 0
      ? [
          {
            kind: "action",
            id: "catalog",
            icon: SvgBookOpen,
            title: t("menu.fromCatalog"),
            onSelect: (views) => views.push("catalog"),
          },
        ]
      : [];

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
          ...catalogRow,
        ]}
        views={{ catalog: catalogView }}
      />
    </Dropdown>
  );
}
