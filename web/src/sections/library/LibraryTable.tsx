"use client";

import {
  createContext,
  useCallback,
  useContext,
  useMemo,
  useState,
  type ReactNode,
} from "react";
import type { SortingState } from "@tanstack/react-table";
import { useTranslations } from "next-intl";
import {
  Button,
  Dropdown,
  OnyxLoader,
  Table,
  Text,
  type DropdownMenuItem,
  type TableColumn,
} from "@opal/components";
import {
  useContextMenuAnchor,
  type UseContextMenuAnchorReturn,
} from "@opal/hooks";
import { Section } from "@opal/layouts";
import { SvgFolder, SvgMoreHorizontal } from "@opal/icons";
import useScreenSize from "@/hooks/useScreenSize";
import { useFormatBytes } from "@/hooks/useFormatBytes";
import { getFileIcon } from "@/lib/utils";
import {
  DEFAULT_LIBRARY_SORT,
  LIBRARY_PAGE_SIZE,
} from "@/lib/library/constants";
import { useLibraryModifiedLabel } from "@/lib/library/labelHooks";
import type {
  LibraryChild,
  LibrarySort,
  LibrarySortState,
} from "@/lib/library/types";

// The sortable columns of the table; the server can also sort by size.
const SORT_COLUMNS: readonly LibrarySort[] = ["name", "updated"];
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

interface LibraryRowMenuProps {
  row: LibraryChild;
  items: DropdownMenuItem[];
}

/** The row's "..." menu. A right-click on the row opens it at the pointer. */
function LibraryRowMenu({ row, items }: LibraryRowMenuProps) {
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

/** A row's key: files and folders have separate id spaces. */
function libraryRowKey(row: Pick<LibraryChild, "kind" | "id">): string {
  return `${row.kind}:${row.id}`;
}

function toSortState(sorting: SortingState): LibrarySortState {
  const first = sorting[0];
  const sort = SORT_COLUMNS.find((column) => column === first?.id);
  if (!first || !sort) return DEFAULT_LIBRARY_SORT;
  return { sort, order: first.desc ? "desc" : "asc" };
}

interface LibraryTableProps {
  label: string;
  /** The current page, in server order (folders first). */
  items: LibraryChild[];
  totalItems: number;
  isLoading?: boolean;
  /** @default LIBRARY_PAGE_SIZE */
  pageSize?: number;
  /** Called with the 0-based page index. */
  onPageChange: (page: number) => void;
  /** The sort at mount. Left out, the columns cannot be sorted. */
  initialSort?: LibrarySortState;
  /** Called with the next sort; the page resets to 0 through `onPageChange`. */
  onSortChange?: (sort: LibrarySortState) => void;
  /** Left out, a row does not open. */
  onOpen?: (row: LibraryChild) => void;
  /** The row menu. An empty list hides the menu button. */
  rowActions?: (row: LibraryChild) => DropdownMenuItem[];
  /** Adds a Location column on wide screens. */
  locationOf?: (row: LibraryChild) => string;
  /**
   * A phone's columns: "details" puts Modified and size under
   * the name; "modified" shows the name and a Modified column.
   * @default "details"
   */
  phoneLayout?: "details" | "modified";
  emptyState?: ReactNode;
}

/**
 * A server-paged list of Library files and folders. Give it a `key` per
 * folder or view, so the page and sort reset when the list changes.
 */
export default function LibraryTable({
  label,
  items,
  totalItems,
  isLoading,
  pageSize = LIBRARY_PAGE_SIZE,
  onPageChange,
  initialSort,
  onSortChange,
  onOpen,
  rowActions,
  locationOf,
  phoneLayout = "details",
  emptyState,
}: LibraryTableProps) {
  const t = useTranslations("library.table");
  const modifiedLabel = useLibraryModifiedLabel();
  const formatBytes = useFormatBytes();
  const { isMobile } = useScreenSize();
  const sortable = initialSort !== undefined;
  const phoneModified = isMobile && phoneLayout === "modified";
  // An empty or failed list has nothing to page through.
  const hasRows = items.length > 0 || totalItems > 0;
  // Kept so a phone/wide layout switch remounts the table with the same sort.
  const [sortState, setSortState] = useState(initialSort);
  const anchor = useContextMenuAnchor();
  const [menuRowKey, setMenuRowKey] = useState<string | null>(null);
  const { virtualAnchor, clear: clearAnchor } = anchor;
  const rowMenuState = useMemo<RowMenuState>(
    () => ({
      rowKey: virtualAnchor ? menuRowKey : null,
      virtualAnchor,
      close: () => {
        setMenuRowKey(null);
        clearAnchor();
      },
    }),
    [menuRowKey, virtualAnchor, clearAnchor]
  );
  const rowMenuItems = useCallback(
    (row: LibraryChild) => rowActions?.(row) ?? [],
    [rowActions]
  );

  // Stable columns keep the cells, and an open row menu, across re-renders.
  const columns = useMemo((): TableColumn<LibraryChild>[] => {
    // A phone has no Modified or Size column, so the name's line shows them.
    const phoneDetails = (row: LibraryChild) => {
      const modified = modifiedLabel(row.updated_at);
      return row.size === null
        ? modified
        : t("details", { modified, size: formatBytes(row.size) });
    };

    const nameColumn: TableColumn<LibraryChild> = {
      kind: "data",
      field: "name",
      title: t("columns.name"),
      weight: phoneModified ? 65 : isMobile ? 100 : locationOf ? 42 : 56,
      truncate: true,
      sortable,
      hideable: false,
      cell: (name, row) =>
        isMobile && !phoneModified ? (
          // Stretch, so a long name is cut with an ellipsis at the cell edge.
          <Section gap={0} alignItems="stretch" height="auto">
            <Text
              as="p"
              font="main-ui-body"
              color="text-04"
              maxLines={1}
              overflowTooltip
            >
              {name}
            </Text>
            <Text as="p" font="secondary-body" color="text-03" maxLines={1}>
              {phoneDetails(row)}
            </Text>
          </Section>
        ) : (
          <Text
            font="main-ui-body"
            color="text-04"
            maxLines={1}
            overflowTooltip
          >
            {name}
          </Text>
        ),
    };

    return [
      {
        kind: "qualifier",
        content: "icon",
        icon: (row) =>
          row.kind === "folder" ? SvgFolder : getFileIcon(row.name),
      },
      nameColumn,
      ...(locationOf && !isMobile
        ? [
            {
              kind: "display" as const,
              id: "location",
              title: t("columns.location"),
              width: { weight: 18 },
              cell: (row: LibraryChild) => (
                <Text
                  font="main-ui-body"
                  color="text-03"
                  maxLines={1}
                  overflowTooltip
                >
                  {locationOf(row)}
                </Text>
              ),
            },
          ]
        : []),
      {
        kind: "data",
        field: "updated_at",
        id: "updated",
        title: t("columns.updated"),
        weight: phoneModified ? 35 : locationOf ? 20 : 18,
        sortable,
        cell: (updatedAt) => (
          <Text font="main-ui-body" color="text-03" maxLines={1}>
            {modifiedLabel(updatedAt)}
          </Text>
        ),
      },
      {
        kind: "actions",
        // A phone has no Modified header, so it sorts from this popover.
        showSorting: sortable && isMobile,
        showColumnVisibility: false,
        cell: (row) => {
          const menu = rowMenuItems(row);
          if (menu.length === 0) return null;
          return <LibraryRowMenu row={row} items={menu} />;
        },
      },
    ];
  }, [
    formatBytes,
    isMobile,
    locationOf,
    modifiedLabel,
    phoneModified,
    rowMenuItems,
    sortable,
    t,
  ]);

  return (
    <RowMenuContext.Provider value={rowMenuState}>
      <Table
        key={isMobile ? "phone" : "wide"}
        label={label}
        appearance="list"
        revealControls
        items={items}
        columns={columns}
        // A phone shows the date and size under the name instead.
        initialColumnVisibility={
          isMobile && !phoneModified ? { updated: false } : undefined
        }
        getRowId={libraryRowKey}
        pageSize={pageSize}
        footer={hasRows ? { units: t("units") } : undefined}
        selectionBehavior="no-select"
        onRowClick={onOpen}
        onRowContextMenu={(row, event) => {
          // A row with no menu keeps the browser's own menu.
          if (rowMenuItems(row).length === 0) return;
          anchor.openAt(event);
          // The menu takes its keys on its trigger, so focus goes there.
          event.currentTarget
            .querySelector<HTMLElement>("[aria-haspopup]")
            ?.focus();
          setMenuRowKey(libraryRowKey(row));
        }}
        getRowLabel={
          onOpen ? (row) => t("open", { name: row.name }) : undefined
        }
        initialSorting={
          sortState
            ? [{ id: sortState.sort, desc: sortState.order === "desc" }]
            : undefined
        }
        serverSide={{
          totalItems,
          isLoading,
          // The server always sorts, so the table never shows "no sort".
          enableSortingRemoval: false,
          onPaginationChange: (pageIndex) => onPageChange(pageIndex),
          onSortingChange: (sorting) => {
            const next = toSortState(sorting);
            if (sortable) setSortState(next);
            onSortChange?.(next);
          },
          onQueryChange: () => undefined,
        }}
        // The empty state waits for the first page, so a loading list never
        // reads as empty.
        emptyState={
          isLoading && items.length === 0 ? (
            <Section height="auto" padding={4}>
              <OnyxLoader size={32} />
            </Section>
          ) : (
            emptyState && (
              <Section height="auto" padding={4}>
                {emptyState}
              </Section>
            )
          )
        }
      />
    </RowMenuContext.Provider>
  );
}
