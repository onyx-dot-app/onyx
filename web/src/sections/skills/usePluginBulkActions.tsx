"use client";

import { useEffect, type ReactNode } from "react";
import { useTranslations } from "next-intl";
import { Button, MessageCard } from "@opal/components";
import MoreMenu from "@/sections/customize/MoreMenu";
import { ConfirmationModalLayout, Content, Section } from "@opal/layouts";
import { SvgAlertTriangle, SvgShare, SvgTrash } from "@opal/icons";
import {
  useInstallationMenuItem,
  usePluginBulkSelection,
  type PluginNoun,
  type PluginEnablement,
} from "@/lib/skills/hooks";
import { usePermissionAuthority } from "@/lib/permissions/hooks";
import { Permission } from "@/lib/types";
import type { CustomSkill } from "@/lib/skills/types";
import { skillIcon } from "@/sections/customize/skillIcon";
import BulkSkillSharingModal from "@/sections/modals/skills/BulkSkillSharingModal";
import PagedList from "@/sections/customize/PagedList";

interface PluginBulkActionsOptions {
  items: readonly CustomSkill[];
  enablement: Pick<PluginEnablement, "isPending" | "enabledOf">;
  noun: PluginNoun;
}

export interface PluginBulkActions {
  selectedIds: ReadonlySet<string>;
  select: (ids: ReadonlySet<string>) => void;
  busy: boolean;
  /** Opens the delete confirm for exactly these skills. */
  confirmDelete: (items: CustomSkill[]) => void;
  /** The bulk menu for the toolbar, or nothing with no selection. */
  toolbarActions: ReactNode;
  /** The report of the skills the last bulk action could not change. */
  failures: ReactNode;
  modals: ReactNode;
}

/** The bulk toolbar actions, failure report and dialogs for an admin table
 * of skills or plugins. */
export function usePluginBulkActions({
  items,
  enablement,
  noun,
}: PluginBulkActionsOptions): PluginBulkActions {
  const bulkCopy = useTranslations("skills.bulk");
  const pluginNounCopy = useTranslations("plugins.bulk");
  const nounCopy = noun === "plugin" ? pluginNounCopy : bulkCopy;
  const {
    selectedIds,
    select,
    selectedItems,
    deleteTargets,
    canShareSelected,
    busy,
    locked,
    deleteLocked,
    failures,
    failuresTitle,
    sharingOpen,
    setSharingOpen,
    deleteModal,
    confirmDelete,
    run,
  } = usePluginBulkSelection({ items, enablement, noun });
  const installationItem = useInstallationMenuItem();
  const { isGlobalHolder: isOrganizationManager } = usePermissionAuthority(
    Permission.MANAGE_PLUGINS
  );

  // A sync can remove every selected plugin; Share has nothing left to save.
  const nothingSelected = selectedItems.length === 0;
  useEffect(() => {
    if (nothingSelected) setSharingOpen(false);
  }, [nothingSelected, setSharingOpen]);

  const toolbarActions = selectedItems.length > 0 && (
    <MoreMenu
      label={bulkCopy("moreActions")}
      // The level submenu has a description on each row, as on a row menu.
      width={60}
      maxHeight="24rem"
      disabled={locked}
      items={[
        // As on a row: only an organization manager sets the install setting.
        ...(isOrganizationManager
          ? [
              installationItem(selectedItems, {
                disabled: !canShareSelected,
                onSelect: (policy) =>
                  void run("share", { installation_policy: policy }),
              }),
            ]
          : []),
        {
          kind: "action",
          id: "share",
          icon: SvgShare,
          title: bulkCopy("editSharing"),
          disabled: !canShareSelected,
          onSelect: () => setSharingOpen(true),
        },
        {
          kind: "group",
          items: [
            {
              kind: "action",
              id: "delete",
              icon: SvgTrash,
              title: bulkCopy("delete"),
              danger: true,
              disabled: selectedItems.some((item) => !item.can_delete),
              onSelect: () => confirmDelete(selectedItems),
            },
          ],
        },
      ]}
    />
  );

  const failureReport = failures.length > 0 && (
    <MessageCard
      variant="error"
      title={failuresTitle}
      description={failures
        .map((failure) => `${failure.name}: ${failure.detail}`)
        .join("\n")}
    />
  );

  const singleDeleteTarget =
    deleteTargets.length === 1 ? deleteTargets[0] : undefined;

  const modals = (
    <>
      <BulkSkillSharingModal
        // A new target set starts a new draft: a staged publish must not carry
        // over to other skills.
        key={selectedItems
          .map((item) => item.id)
          .sort()
          .join(",")}
        nounCopy={nounCopy}
        items={selectedItems}
        open={sharingOpen}
        saving={busy}
        onClose={() => setSharingOpen(false)}
        onSave={(sharing) => run("share", sharing)}
      />
      <deleteModal.Provider>
        <ConfirmationModalLayout
          icon={SvgAlertTriangle}
          title={
            singleDeleteTarget
              ? nounCopy("deleteOneTitle", { name: singleDeleteTarget.name })
              : nounCopy("deleteTitle", { count: deleteTargets.length })
          }
          description={
            singleDeleteTarget
              ? nounCopy("deleteOneDescription")
              : nounCopy("deleteDescription", { count: deleteTargets.length })
          }
          onClose={() => {
            if (!busy) deleteModal.toggle(false);
          }}
          submit={
            <Button
              variant="danger"
              disabled={deleteLocked}
              onClick={() => void run("delete")}
            >
              {bulkCopy("delete")}
            </Button>
          }
        >
          <PagedList items={deleteTargets}>
            {(shown) => (
              <Section role="list" height="auto" alignItems="stretch" gap={2}>
                {shown.map((item) => (
                  <Section
                    key={item.id}
                    role="listitem"
                    height="auto"
                    alignItems="stretch"
                  >
                    <Content
                      font="main-ui-body"
                      icon={skillIcon(item)}
                      title={item.name}
                    />
                  </Section>
                ))}
              </Section>
            )}
          </PagedList>
        </ConfirmationModalLayout>
      </deleteModal.Provider>
    </>
  );

  return {
    selectedIds,
    select,
    busy,
    confirmDelete,
    toolbarActions,
    failures: failureReport,
    modals,
  };
}
