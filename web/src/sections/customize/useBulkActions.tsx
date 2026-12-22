"use client";

import { Fragment, useEffect, type ReactNode } from "react";
import { useTranslations } from "next-intl";
import { Button, MessageCard } from "@opal/components";
import { ConfirmationModalLayout, Content, Section } from "@opal/layouts";
import { SvgAlertTriangle, SvgShare, SvgTrash } from "@opal/icons";
import type { IconFunctionComponent } from "@opal/types";
import MoreMenu from "@/sections/customize/MoreMenu";
import type { DropdownMenuItem } from "@opal/components";
import PagedList from "@/sections/customize/PagedList";
import {
  bulkKey,
  type BulkItem,
  type BulkSelection,
} from "@/hooks/useBulkSelection";

/** The words of the delete confirm, in the words of its rows. */
export interface BulkDeleteCopy {
  oneTitle: (name: string) => string;
  oneDescription: string;
  title: (count: number) => string;
  description: (count: number) => string;
}

/** What the sharing dialog of a bulk table gets. */
export interface BulkSharingProps<T, S> {
  items: readonly T[];
  open: boolean;
  saving: boolean;
  onClose: () => void;
  onSave: (sharing: S) => Promise<void>;
}

interface BulkActionsOptions<T extends BulkItem, S> {
  selection: Omit<BulkSelection<T, S>, "failedAction">;
  /** The title of the failure report of the last action. */
  failuresTitle: string;
  deleteCopy: BulkDeleteCopy;
  canDelete: (item: T) => boolean;
  icon: (item: T) => IconFunctionComponent;
  /** The dialog that changes the sharing of the selection. */
  sharing: (props: BulkSharingProps<T, S>) => ReactNode;
  /** Menu items before Edit sharing that set one value on the whole
   * selection, such as the install setting. `share` sends that change. */
  leadingItems?: (
    items: T[],
    options: { canShare: boolean; share: (sharing: S) => void }
  ) => DropdownMenuItem[];
}

export interface BulkActions<T> {
  selectedIds: ReadonlySet<string>;
  select: (ids: ReadonlySet<string>) => void;
  busy: boolean;
  /** Opens the delete confirm for exactly these items. */
  confirmDelete: (items: T[]) => void;
  /** The bulk menu for the toolbar, or nothing with no selection. */
  toolbarActions: ReactNode;
  /** The report of the items the last bulk action could not change. */
  failures: ReactNode;
  modals: ReactNode;
}

/** The bulk toolbar actions, failure report and dialogs of an admin table. */
export function useBulkActions<T extends BulkItem, S>({
  selection,
  failuresTitle,
  deleteCopy,
  canDelete,
  icon,
  sharing,
  leadingItems,
}: BulkActionsOptions<T, S>): BulkActions<T> {
  const bulkCopy = useTranslations("skills.bulk");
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
    sharingOpen,
    setSharingOpen,
    deleteModal,
    confirmDelete,
    run,
  } = selection;

  // A sync can remove every selected item; Share has nothing left to save.
  const nothingSelected = selectedItems.length === 0;
  useEffect(() => {
    if (nothingSelected) setSharingOpen(false);
  }, [nothingSelected, setSharingOpen]);

  const toolbarActions = selectedItems.length > 0 && (
    <MoreMenu
      label={bulkCopy("moreActions")}
      // A level submenu has a description on each row, as on a row menu.
      width={60}
      maxHeight="24rem"
      disabled={locked}
      items={[
        ...(leadingItems?.(selectedItems, {
          canShare: canShareSelected,
          share: (next) => void run("share", next),
        }) ?? []),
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
              disabled: selectedItems.some((item) => !canDelete(item)),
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
      {/* A new target set starts a new draft: a staged change must not
          carry over to other items. */}
      <Fragment key={selectedItems.map(bulkKey).sort().join(",")}>
        {sharing({
          items: selectedItems,
          open: sharingOpen,
          saving: busy,
          onClose: () => setSharingOpen(false),
          onSave: (next) => run("share", next),
        })}
      </Fragment>
      <deleteModal.Provider>
        <ConfirmationModalLayout
          icon={SvgAlertTriangle}
          title={
            singleDeleteTarget
              ? deleteCopy.oneTitle(singleDeleteTarget.name)
              : deleteCopy.title(deleteTargets.length)
          }
          description={
            singleDeleteTarget
              ? deleteCopy.oneDescription
              : deleteCopy.description(deleteTargets.length)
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
                    key={bulkKey(item)}
                    role="listitem"
                    height="auto"
                    alignItems="stretch"
                  >
                    <Content
                      font="main-ui-body"
                      icon={icon(item)}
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
