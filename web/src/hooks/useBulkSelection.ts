"use client";

import { useEffect, useMemo, useState } from "react";
import { useCreateModal, type ModalCreationInterface } from "@opal/components";
import { toast } from "@opal/layouts";

export type BulkAction = "share" | "delete";

/** A row of an admin table that bulk actions change. */
export interface BulkItem {
  id: string | number;
  name: string;
}

export interface BulkFailure {
  name: string;
  detail: string;
}

/** What a bulk request changed, by item id. */
export interface BulkResult<Id> {
  succeeded: Id[];
  failed: { id: Id; detail: string }[];
}

/** The messages of a bulk action, in the words of its rows. */
export interface BulkRunCopy {
  /** "3 skills updated", "2 agents deleted". */
  done: (action: BulkAction, count: number) => string;
  /** "1 skill could not be updated". */
  failure: (action: BulkAction, count: number) => string;
  /** The request failed as a whole. */
  failed: string;
  /** The list did not load again after the action. */
  refreshFailed: string;
}

/** How a list sends its bulk actions and loads again after them. */
export interface BulkAdapter<T extends BulkItem, S> {
  send: (
    action: BulkAction,
    targets: T[],
    sharing?: S
  ) => Promise<BulkResult<T["id"]>>;
  /** Drops the deleted items from the cached list at once, so a failed
   * refresh does not show them. */
  dropDeleted?: (deleted: ReadonlySet<string>) => Promise<void>;
  /** Loads the list again. False when the load failed. */
  refresh: () => Promise<boolean>;
  canShare: (item: T) => boolean;
  /** A row change of this item is in flight; a bulk action waits for it. */
  isPending?: (key: string) => boolean;
  copy: BulkRunCopy;
}

interface BulkSelectionOptions<T extends BulkItem, S> {
  items: readonly T[];
  adapter: BulkAdapter<T, S>;
}

export interface BulkSelection<T extends BulkItem, S> {
  /** The selected rows, by `bulkKey`. */
  selectedIds: ReadonlySet<string>;
  select: (ids: ReadonlySet<string>) => void;
  selectedItems: T[];
  /** The items the delete confirm lists. */
  deleteTargets: T[];
  canShareSelected: boolean;
  busy: boolean;
  /** A bulk action or a row change of the selection is in flight. */
  locked: boolean;
  /** A bulk action or a row change of the delete targets is in flight. */
  deleteLocked: boolean;
  failures: BulkFailure[];
  /** The title of the failure report of the last action. */
  failuresTitle: string;
  sharingOpen: boolean;
  setSharingOpen: (open: boolean) => void;
  deleteModal: ModalCreationInterface;
  /** Opens the delete confirm for exactly these items. */
  confirmDelete: (items: T[]) => void;
  /** True when the request came back, failures for some items included;
   * false when it did not run or failed as a whole. */
  run: (action: BulkAction, sharing?: S) => Promise<boolean>;
}

/** The table row id of an item. */
export function bulkKey(item: BulkItem): string {
  return String(item.id);
}

/** Selection plus bulk share and delete requests for an admin table. The
 * adapter sends the requests and loads the list again. */
export function useBulkSelection<T extends BulkItem, S>({
  items,
  adapter,
}: BulkSelectionOptions<T, S>): BulkSelection<T, S> {
  const { copy, isPending = () => false } = adapter;
  const [selectedIds, setSelectedIds] = useState<ReadonlySet<string>>(
    new Set()
  );
  const [busy, setBusy] = useState(false);
  const [sharingOpen, setSharingOpen] = useState(false);
  const deleteModal = useCreateModal();
  const [failures, setFailures] = useState<BulkFailure[]>([]);
  const [failedAction, setFailedAction] = useState<BulkAction>("share");

  const selectedItems = items.filter((item) => selectedIds.has(bulkKey(item)));
  // An item deleted elsewhere leaves the list but may stay in the selection.
  const listedSelectedIds = useMemo(
    () => new Set(items.map(bulkKey).filter((key) => selectedIds.has(key))),
    [items, selectedIds]
  );
  // A search or filter keeps the selected rows that stay listed and drops
  // the others, so they do not come back selected.
  useEffect(() => {
    if (listedSelectedIds.size !== selectedIds.size)
      setSelectedIds(listedSelectedIds);
  }, [listedSelectedIds, selectedIds]);
  // Snapshotted on open: the selection clears when the delete lands, while
  // the card still fades out.
  const [deleteTargets, setDeleteTargets] = useState<T[]>([]);
  const canShareSelected =
    selectedItems.length > 0 && selectedItems.every(adapter.canShare);
  // A row change still in flight must settle before a bulk action may race it.
  const locked = busy || selectedItems.some((item) => isPending(bulkKey(item)));
  // Delete races only a change of the items it deletes, not of the selection.
  const deleteLocked =
    busy || deleteTargets.some((item) => isPending(bulkKey(item)));

  async function run(action: BulkAction, sharing?: S) {
    // Delete acts on exactly the items its confirm listed.
    const targets = action === "delete" ? deleteTargets : selectedItems;
    if (action === "delete" ? deleteLocked : locked) return false;
    if (targets.length === 0) return false;
    setBusy(true);
    setFailures([]);
    try {
      const result = await adapter.send(action, targets, sharing);
      if (action === "delete") {
        // A row delete may target an item outside the selection.
        const deleted = new Set(result.succeeded.map(String));
        setSelectedIds(
          (current) => new Set([...current].filter((id) => !deleted.has(id)))
        );
        await adapter.dropDeleted?.(deleted);
      } else {
        setSelectedIds(
          new Set(result.failed.map((failure) => String(failure.id)))
        );
      }
      // Names come from the request targets: an item deleted elsewhere in the
      // meantime is gone from the refreshed list but must still be reported.
      setFailedAction(action);
      setFailures(
        result.failed.map((failure) => ({
          name:
            targets.find((item) => item.id === failure.id)?.name ??
            String(failure.id),
          detail: failure.detail,
        }))
      );
      if (result.succeeded.length)
        toast.success(copy.done(action, result.succeeded.length));
      if (result.failed.length)
        toast.error(copy.failure(action, result.failed.length));
      // Another action's dialog may have opened while this one ran.
      if (action === "share") setSharingOpen(false);
      if (action === "delete") deleteModal.toggle(false);
      if (!(await adapter.refresh())) toast.error(copy.refreshFailed);
      return true;
    } catch (error) {
      toast.error(error instanceof Error ? error.message : copy.failed);
      return false;
    } finally {
      setBusy(false);
    }
  }

  function confirmDelete(targets: T[]) {
    setDeleteTargets(targets);
    deleteModal.toggle(true);
  }

  return {
    selectedIds: listedSelectedIds,
    select: setSelectedIds,
    selectedItems,
    deleteTargets,
    canShareSelected,
    busy,
    locked,
    deleteLocked,
    failures,
    failuresTitle: copy.failure(failedAction, failures.length),
    sharingOpen,
    setSharingOpen,
    deleteModal,
    confirmDelete,
    run,
  };
}
