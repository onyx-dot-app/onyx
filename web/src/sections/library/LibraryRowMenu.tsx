"use client";

import {
  createContext,
  useCallback,
  useContext,
  useMemo,
  useState,
  type MouseEvent,
} from "react";
import { useTranslations } from "next-intl";
import { Button, Dropdown, type DropdownMenuItem } from "@opal/components";
import {
  useContextMenuAnchor,
  type UseContextMenuAnchorReturn,
} from "@opal/hooks";
import { SvgMoreHorizontal } from "@opal/icons";
import type { LibraryChild } from "@/lib/library/types";

/** A row's key: files and folders have separate id spaces. */
export function libraryRowKey(row: Pick<LibraryChild, "kind" | "id">): string {
  return `${row.kind}:${row.id}`;
}

interface RowMenuState {
  /** The row whose menu a right-click opened, or null. */
  rowKey: string | null;
  virtualAnchor: UseContextMenuAnchorReturn["virtualAnchor"];
  close: () => void;
}

// A context, not a column dependency: new columns would close an open menu.
const RowMenuContext = createContext<RowMenuState>({
  rowKey: null,
  virtualAnchor: undefined,
  close: () => undefined,
});

export const LibraryRowMenuProvider = RowMenuContext.Provider;

/** The right-click menu of a list: give `state` to `LibraryRowMenuProvider`
 * and call `openAt` from the row's context menu event. */
export function useLibraryRowMenu(
  rowActions?: (row: LibraryChild) => DropdownMenuItem[]
) {
  const { virtualAnchor, clear, openAt: anchorAt } = useContextMenuAnchor();
  const [rowKey, setRowKey] = useState<string | null>(null);
  const state = useMemo<RowMenuState>(
    () => ({
      rowKey: virtualAnchor ? rowKey : null,
      virtualAnchor,
      close: () => {
        setRowKey(null);
        clear();
      },
    }),
    [rowKey, virtualAnchor, clear]
  );
  const itemsOf = useCallback(
    (row: LibraryChild) => rowActions?.(row) ?? [],
    [rowActions]
  );
  function openAt(row: LibraryChild, event: MouseEvent<HTMLElement>) {
    // A row with no menu keeps the browser's own menu.
    if (itemsOf(row).length === 0) return;
    anchorAt(event);
    // The menu takes its keys on its trigger, so focus goes there.
    event.currentTarget.querySelector<HTMLElement>("[aria-haspopup]")?.focus();
    setRowKey(libraryRowKey(row));
  }
  return { state, itemsOf, openAt };
}

interface LibraryRowMenuProps {
  row: LibraryChild;
  items: DropdownMenuItem[];
}

/** The row's "..." menu. A right-click on the row opens it at the pointer. */
export function LibraryRowMenu({ row, items }: LibraryRowMenuProps) {
  const t = useTranslations("library.table");
  const { rowKey, virtualAnchor, close } = useContext(RowMenuContext);
  const [open, setOpen] = useState(false);
  const atPoint = rowKey === libraryRowKey(row);

  return (
    <Dropdown
      align="end"
      open={open || atPoint}
      onOpenChange={(next) => {
        setOpen(next);
        if (!next && atPoint) close();
      }}
      virtualAnchor={atPoint ? virtualAnchor : undefined}
    >
      <Dropdown.Trigger asChild>
        <Button
          size="sm"
          prominence="tertiary"
          icon={SvgMoreHorizontal}
          aria-label={t("menu", { name: row.name })}
          tooltip={t("menu", { name: row.name })}
        />
      </Dropdown.Trigger>
      <Dropdown.Data
        label={t("menu", { name: row.name })}
        // The default 15rem cap hides "Delete" below a scroll.
        maxHeight="none"
        items={items}
      />
    </Dropdown>
  );
}
