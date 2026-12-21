"use client";

import { useTranslations } from "next-intl";
import type { DropdownMenuItem } from "@opal/components";
import { SvgArrowUpRight, SvgTrash } from "@opal/icons";
import type { AdminIntegration } from "@/lib/integrations/types";
import {
  useIntegrationDelete,
  type IntegrationDeleteOptions,
} from "@/lib/integrations/hooks";
import MoreMenu from "@/sections/customize/MoreMenu";

interface IntegrationAdminMenuProps extends IntegrationDeleteOptions {
  integration: Pick<AdminIntegration, "id" | "name" | "can_delete">;
  /** Opens the integration's page; a table row passes it for View details. */
  onOpen?: () => void;
  /** Rows between View details and Delete, such as Disconnect on a card. */
  extraItems?: DropdownMenuItem[];
}

/** The "…" menu of an integration's row or card. */
export default function IntegrationAdminMenu({
  integration,
  own,
  onDeleted,
  onOpen,
  extraItems = [],
}: IntegrationAdminMenuProps) {
  const t = useTranslations("admin.integrations.detail.overview");
  const tableCopy = useTranslations("skills.adminTable");
  const deletion = useIntegrationDelete({ integration, own, onDeleted });

  const rows: (DropdownMenuItem | false | undefined)[] = [
    onOpen && {
      kind: "action",
      id: "open",
      icon: SvgArrowUpRight,
      title: tableCopy("viewDetails"),
      onSelect: onOpen,
    },
    ...extraItems,
    integration.can_delete && {
      kind: "action",
      id: "delete",
      icon: SvgTrash,
      title: t("delete.label"),
      danger: true,
      onSelect: deletion.ask,
    },
  ];
  const items = rows.filter((row): row is DropdownMenuItem => Boolean(row));
  if (items.length === 0) return null;

  return (
    <>
      <MoreMenu
        label={t("menuFor", { name: integration.name })}
        items={items}
      />
      {deletion.modal}
    </>
  );
}
