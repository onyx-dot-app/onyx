"use client";

import { useState, type ReactNode } from "react";
import { useTranslations } from "next-intl";
import { useCreateModal, type DropdownMenuItem } from "@opal/components";
import { toast } from "@opal/layouts";
import { SvgRefreshCw, SvgXCircle, SvgUserSync, SvgUsers } from "@opal/icons";
import { fetchErrorDetail } from "@/lib/fetcher";
import {
  replaceMarketplaceLogin,
  syncMarketplace,
} from "@/lib/marketplaces/api";
import type {
  MarketplaceDetail,
  MarketplaceSummary,
} from "@/lib/marketplaces/types";
import MarketplaceDefaultAccessModal from "@/sections/marketplaces/MarketplaceDefaultAccessModal";
import RemoveMarketplaceModal from "@/sections/marketplaces/RemoveMarketplaceModal";

interface MarketplaceActionsOptions {
  /** Reloads what shows the marketplaces after an action. */
  refresh: () => Promise<void>;
  onRemoved?: (marketplace: MarketplaceSummary) => void;
}

interface MarketplaceActions {
  /** The ids of the marketplaces with an action in flight. */
  busy: ReadonlySet<string>;
  syncNow: (marketplace: MarketplaceSummary) => void;
  /** Asks to confirm, then removes the marketplace. */
  remove: (marketplace: MarketplaceSummary) => void;
  /** `besideButtons` leaves out Sync now and Remove, which then show as
   * buttons beside the menu. */
  menu: (
    marketplace: MarketplaceSummary,
    options?: { besideButtons?: boolean }
  ) => DropdownMenuItem[];
  /** The dialogs that the menu opens. Render them once. */
  modals: ReactNode;
}

/** Sync, default access, login and remove for the marketplaces a user manages. */
export function useMarketplaceActions({
  refresh,
  onRemoved,
}: MarketplaceActionsOptions): MarketplaceActions {
  const t = useTranslations("plugins.marketplaces");
  const [busy, setBusy] = useState<ReadonlySet<string>>(new Set());
  const [defaultTarget, setDefaultTarget] = useState<MarketplaceSummary | null>(
    null
  );
  const [removeTarget, setRemoveTarget] = useState<MarketplaceSummary | null>(
    null
  );
  const removeModal = useCreateModal();

  async function act(
    row: MarketplaceSummary,
    call: (id: string) => Promise<MarketplaceDetail>,
    success: string,
    failure: string,
    warning?: (detail: MarketplaceDetail) => string | null
  ) {
    setBusy((current) => new Set(current).add(row.id));
    try {
      const detail = await call(row.id);
      await refresh();
      const caution = warning?.(detail) ?? null;
      if (caution) toast.warning(caution);
      else toast.success(success);
    } catch (caught) {
      toast.error(fetchErrorDetail(caught) ?? failure);
    } finally {
      setBusy((current) => {
        const next = new Set(current);
        next.delete(row.id);
        return next;
      });
    }
  }

  function syncNow(row: MarketplaceSummary) {
    void act(
      row,
      syncMarketplace,
      t("sync.requested", { name: row.name }),
      t("sync.failed")
    );
  }

  function remove(row: MarketplaceSummary) {
    setRemoveTarget(row);
    removeModal.toggle(true);
  }

  function menu(
    row: MarketplaceSummary,
    { besideButtons = false }: { besideButtons?: boolean } = {}
  ): DropdownMenuItem[] {
    const disabled = busy.has(row.id);
    const items: DropdownMenuItem[] = [
      {
        kind: "group",
        items: [
          ...(besideButtons
            ? []
            : [
                {
                  kind: "action" as const,
                  id: "sync",
                  icon: SvgRefreshCw,
                  title: t("sync.now"),
                  disabled: disabled || row.syncing,
                  onSelect: () => syncNow(row),
                },
              ]),
          ...(row.scope === "company"
            ? [
                {
                  kind: "action" as const,
                  id: "default-access",
                  icon: SvgUsers,
                  title: t("defaultAccess.title"),
                  disabled,
                  onSelect: () => setDefaultTarget(row),
                },
              ]
            : []),
          {
            kind: "action",
            id: "replace-login",
            icon: SvgUserSync,
            title: t("replaceLogin.label"),
            description: t("replaceLogin.description"),
            disabled,
            onSelect: () =>
              void act(
                row,
                replaceMarketplaceLogin,
                t("replaceLogin.done", { name: row.name }),
                t("replaceLogin.failed"),
                (detail) =>
                  detail.login_has_github
                    ? null
                    : t("replaceLogin.doneWithoutGithub", { name: row.name })
              ),
          },
        ],
      },
    ];
    if (besideButtons) return items;
    return [
      ...items,
      {
        kind: "group",
        items: [
          {
            kind: "action",
            id: "remove",
            icon: SvgXCircle,
            title: t("remove.label"),
            danger: true,
            disabled,
            onSelect: () => remove(row),
          },
        ],
      },
    ];
  }

  const modals = (
    <>
      {defaultTarget && (
        <MarketplaceDefaultAccessModal
          marketplace={defaultTarget}
          onClose={() => setDefaultTarget(null)}
          onSaved={() => {
            setDefaultTarget(null);
            void refresh();
          }}
        />
      )}
      <removeModal.Provider>
        {removeTarget && (
          <RemoveMarketplaceModal
            marketplace={removeTarget}
            onClose={() => removeModal.toggle(false)}
            onRemoved={() => {
              removeModal.toggle(false);
              setRemoveTarget(null);
              void refresh();
              onRemoved?.(removeTarget);
            }}
          />
        )}
      </removeModal.Provider>
    </>
  );

  return { busy, syncNow, remove, menu, modals };
}
