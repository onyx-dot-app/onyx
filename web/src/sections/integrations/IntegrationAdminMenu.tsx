"use client";

import { useState } from "react";
import { useTranslations } from "next-intl";
import { useSWRConfig } from "swr";
import { Button, Dropdown, type DropdownMenuItem } from "@opal/components";
import { ConfirmationModalLayout, toast } from "@opal/layouts";
import {
  SvgArrowUpRight,
  SvgMoreHorizontal,
  SvgPlayCircle,
  SvgXCircle,
} from "@opal/icons";
import { deleteIntegration, updateIntegration } from "@/lib/integrations/svc";
import type { AdminIntegration } from "@/lib/integrations/types";
import { useRefreshIntegrationLists } from "@/lib/integrations/hooks";
import { SWR_KEYS } from "@/lib/swr-keys";
import InstallToggleButton from "@/sections/customize/InstallToggleButton";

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

  async function refresh() {
    await Promise.all([
      mutate(SWR_KEYS.adminIntegrations),
      mutate(SWR_KEYS.adminIntegration(integration.id)),
    ]);
  }

  async function turnOn() {
    setBusy(true);
    try {
      await updateIntegration(integration.id, { enabled: true });
      await refresh();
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

  const items: DropdownMenuItem[] = [
    ...(onOpen
      ? [
          {
            kind: "action" as const,
            id: "open",
            icon: SvgArrowUpRight,
            title: tableCopy("viewDetails"),
            onSelect: onOpen,
          },
        ]
      : []),
    ...(integration.can_manage && !integration.enabled
      ? [
          {
            kind: "action" as const,
            id: "turnOn",
            icon: SvgPlayCircle,
            title: t("turnOn"),
            disabled: busy,
            onSelect: () => void turnOn(),
          },
        ]
      : []),
    ...(integration.can_delete
      ? [
          {
            kind: "action" as const,
            id: "delete",
            icon: SvgXCircle,
            title: t("delete.label"),
            danger: true,
            onSelect: () => setConfirmDelete(true),
          },
        ]
      : []),
  ];
  if (items.length === 0) return null;
  const label = t("menuFor", { name: integration.name });

  return (
    <>
      {placement === "header" ? (
        <>
          {integration.can_manage && !integration.enabled && (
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
        <Dropdown align="end" width={40}>
          <Dropdown.Trigger asChild>
            <Button
              size="sm"
              prominence="tertiary"
              icon={SvgMoreHorizontal}
              aria-label={label}
              tooltip={t("menu")}
            />
          </Dropdown.Trigger>
          <Dropdown.Data label={label} items={items} />
        </Dropdown>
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
