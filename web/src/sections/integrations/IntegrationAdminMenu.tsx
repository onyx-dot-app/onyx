"use client";

import { useState } from "react";
import { useTranslations } from "next-intl";
import { useSWRConfig } from "swr";
import { Button, type DropdownMenuItem } from "@opal/components";
import { ConfirmationModalLayout, toast } from "@opal/layouts";
import { SvgArrowUpRight, SvgPlayCircle, SvgXCircle } from "@opal/icons";
import { deleteIntegration, updateIntegration } from "@/lib/integrations/svc";
import type { AdminIntegration } from "@/lib/integrations/types";
import { useRefreshIntegrationLists } from "@/lib/integrations/hooks";
import { SWR_KEYS } from "@/lib/swr-keys";
import InstallToggleButton from "@/sections/customize/InstallToggleButton";
import MoreMenu from "@/sections/customize/MoreMenu";

interface IntegrationAdminMenuProps {
  integration: AdminIntegration;
  /** Runs after a delete, for example to leave the deleted integration's page. */
  onDeleted?: () => void;
  /** A table row gets the "…" menu. A page header gets the actions as
   * buttons, as the plugin and skill pages do. @default "row" */
  placement?: "row" | "header";
  /** Opens the integration's page; a table row passes it for View details. */
  onOpen?: () => void;
}

export default function IntegrationAdminMenu({
  integration,
  onDeleted,
  placement = "row",
  onOpen,
}: IntegrationAdminMenuProps) {
  const t = useTranslations("admin.integrations.detail.overview");
  const tableCopy = useTranslations("skills.adminTable");
  const { mutate } = useSWRConfig();
  const refreshIntegrationLists = useRefreshIntegrationLists();
  const [busy, setBusy] = useState(false);
  const [confirmDelete, setConfirmDelete] = useState(false);

  async function turnOn() {
    setBusy(true);
    try {
      await updateIntegration(integration.id, { enabled: true });
      await Promise.all([
        refreshIntegrationLists(),
        mutate(SWR_KEYS.adminIntegration(integration.id)),
      ]);
    } catch (failure) {
      toast.error(failure instanceof Error ? failure.message : t("saveFailed"));
    } finally {
      setBusy(false);
    }
  }

  async function remove() {
    setBusy(true);
    try {
      await deleteIntegration(integration.id);
      await refreshIntegrationLists();
      toast.success(t("deleted", { name: integration.name }));
      setConfirmDelete(false);
      onDeleted?.();
    } catch (failure) {
      toast.error(
        failure instanceof Error ? failure.message : t("deleteFailed")
      );
    } finally {
      setBusy(false);
    }
  }

  const canTurnOn = integration.can_manage && !integration.enabled;
  const rows: (DropdownMenuItem | false | undefined)[] = [
    onOpen && {
      kind: "action",
      id: "open",
      icon: SvgArrowUpRight,
      title: tableCopy("viewDetails"),
      onSelect: onOpen,
    },
    canTurnOn && {
      kind: "action",
      id: "turnOn",
      icon: SvgPlayCircle,
      title: t("turnOn"),
      disabled: busy,
      onSelect: () => void turnOn(),
    },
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
          {canTurnOn && (
            <Button
              prominence="secondary"
              icon={SvgPlayCircle}
              disabled={busy}
              onClick={() => void turnOn()}
            >
              {t("turnOn")}
            </Button>
          )}
          {integration.can_delete && (
            <InstallToggleButton
              installed
              disabled={busy}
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
