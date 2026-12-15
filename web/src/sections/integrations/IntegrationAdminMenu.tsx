"use client";

import { useState } from "react";
import { useTranslations } from "next-intl";
import { Button, type DropdownMenuItem } from "@opal/components";
import { ConfirmationModalLayout, toast } from "@opal/layouts";
import { SvgArrowUpRight, SvgTrash, SvgXCircle } from "@opal/icons";
import { deleteIntegration } from "@/lib/integrations/svc";
import type { AdminIntegration } from "@/lib/integrations/types";
import { useRefreshIntegrationLists } from "@/lib/integrations/hooks";
import MoreMenu from "@/sections/customize/MoreMenu";
import { fetchErrorDetail } from "@/lib/fetcher";

interface IntegrationAdminMenuProps {
  integration: Pick<AdminIntegration, "id" | "name" | "can_delete">;
  own?: boolean;
  /** Runs after a delete, for example to leave the deleted integration's page. */
  onDeleted?: () => void;
  /** A table row gets the "…" menu. A page header gets the actions as
   * buttons, as the plugin and skill pages do. @default "row" */
  placement?: "row" | "header";
  /** Opens the integration's page; a table row passes it for View details. */
  onOpen?: () => void;
  /** Rows between View details and Delete, such as Disconnect on a card. */
  extraItems?: DropdownMenuItem[];
}

export default function IntegrationAdminMenu({
  integration,
  own = false,
  onDeleted,
  placement = "row",
  onOpen,
  extraItems = [],
}: IntegrationAdminMenuProps) {
  const t = useTranslations("admin.integrations.detail.overview");
  const tableCopy = useTranslations("skills.adminTable");
  const refreshIntegrationLists = useRefreshIntegrationLists();
  const [busy, setBusy] = useState(false);
  const [confirmDelete, setConfirmDelete] = useState(false);

  async function remove() {
    setBusy(true);
    try {
      await deleteIntegration(integration.id, own);
      await refreshIntegrationLists();
      toast.success(t("deleted", { name: integration.name }));
      setConfirmDelete(false);
      onDeleted?.();
    } catch (failure) {
      toast.error(fetchErrorDetail(failure) ?? t("deleteFailed"));
    } finally {
      setBusy(false);
    }
  }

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
      icon: SvgXCircle,
      title: t("delete.label"),
      danger: true,
      onSelect: () => setConfirmDelete(true),
    },
  ];
  const items = rows.filter((row): row is DropdownMenuItem => Boolean(row));
  if (items.length === 0) return null;

  return (
    <>
      {placement === "header" ? (
        <>
          {integration.can_delete && (
            <Button
              prominence="tertiary"
              icon={SvgTrash}
              disabled={busy}
              aria-label={t("delete.label")}
              tooltip={t("delete.label")}
              onClick={() => setConfirmDelete(true)}
            />
          )}
        </>
      ) : (
        <MoreMenu
          label={t("menuFor", { name: integration.name })}
          items={items}
        />
      )}
      {confirmDelete && (
        <ConfirmationModalLayout
          icon={SvgXCircle}
          color="error"
          title={t("delete.confirmTitle", { name: integration.name })}
          onClose={busy ? undefined : () => setConfirmDelete(false)}
          submit={
            <Button
              variant="danger"
              disabled={busy}
              onClick={() => void remove()}
            >
              {t("delete.confirm")}
            </Button>
          }
        >
          {t("delete.confirmDescription")}
        </ConfirmationModalLayout>
      )}
    </>
  );
}
