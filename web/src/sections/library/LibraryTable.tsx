"use client";

import { useMemo, useState, type ReactNode } from "react";
import type { SortingState } from "@tanstack/react-table";
import { useTranslations } from "next-intl";
import {
  Button,
  OnyxLoader,
  Table,
  Text,
  type DropdownMenuItem,
  type TableColumn,
} from "@opal/components";
import { Section } from "@opal/layouts";
import { SvgFolder, SvgSparkle } from "@opal/icons";
import useScreenSize from "@/hooks/useScreenSize";
import { useFormatBytes } from "@/hooks/useFormatBytes";
import {
  DEFAULT_LIBRARY_SORT,
  LIBRARY_PAGE_SIZE,
} from "@/lib/library/constants";
import {
  useLibraryModifiedLabel,
  useLibraryRowLabels,
} from "@/lib/library/labelHooks";
import type {
  LibraryChild,
  LibrarySort,
  LibrarySortState,
} from "@/lib/library/types";
import { libraryFileIcon } from "@/sections/library/LibraryFileIcon";
import {
  LibraryRowMenu,
  LibraryRowMenuProvider,
  libraryRowKey,
  useLibraryRowMenu,
} from "@/sections/library/LibraryRowMenu";

const SORT_COLUMNS: readonly LibrarySort[] = ["name", "updated", "size"];

function toSortState(sorting: SortingState): LibrarySortState {
  const first = sorting[0];
  const sort = SORT_COLUMNS.find((column) => column === first?.id);
  if (!first || !sort) return DEFAULT_LIBRARY_SORT;
  return { sort, order: first.desc ? "desc" : "asc" };
}

interface WideNameProps {
  name: string;
  /** The folder that holds the file, after its name. */
  folder: string | null;
}

/** A row's name on a wide screen; the folder gives way to a long name. */
function WideName({ name, folder }: WideNameProps) {
  return (
    <Section
      flexDirection="row"
      justifyContent="start"
      alignItems="center"
      gap={2}
      height="auto"
    >
      <div className="min-w-0">
        <Text
          as="p"
          font="main-ui-body"
          color="text-05"
          maxLines={1}
          overflowTooltip
        >
          {name}
        </Text>
      </div>
      {folder && (
        <div className="min-w-0 max-w-[40%] shrink-[4]">
          <Text
            as="p"
            font="secondary-body"
            color="text-03"
            maxLines={1}
            overflowTooltip
          >
            {folder}
          </Text>
        </div>
      )}
    </Section>
  );
}

interface AskOnyxButtonProps {
  row: LibraryChild;
  onAskOnyx: (row: LibraryChild) => void;
}

function AskOnyxButton({ row, onAskOnyx }: AskOnyxButtonProps) {
  const t = useTranslations("library.table");
  const label = t("askOnyx", { name: row.name });
  return (
    <Button
      size="sm"
      prominence="tertiary"
      icon={SvgSparkle}
      aria-label={label}
      tooltip={label}
      onClick={() => onAskOnyx(row)}
    />
  );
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
  /** Adds an Ask Onyx button to each file row on wide screens. Keep it
   * stable. */
  onAskOnyx?: (row: LibraryChild) => void;
  /** The viewer's My files root: a row in it names no folder. */
  myRootId?: string | null;
  /** Names a row's folder beside its name on wide screens, for a list of
   * files from many folders. @default false */
  showFolder?: boolean;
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
  onAskOnyx,
  myRootId = null,
  showFolder = false,
  phoneLayout = "details",
  emptyState,
}: LibraryTableProps) {
  const t = useTranslations("library.table");
  const modifiedLabel = useLibraryModifiedLabel();
  const { folderOf, modifiedOf } = useLibraryRowLabels(myRootId);
  const formatBytes = useFormatBytes();
  const { isMobile } = useScreenSize();
  const sortable = initialSort !== undefined;
  const phoneModified = isMobile && phoneLayout === "modified";
  // An empty or failed list has nothing to page through.
  const hasRows = items.length > 0 || totalItems > 0;
  // Kept so a phone/wide layout switch remounts the table with the same sort.
  const [sortState, setSortState] = useState(initialSort);
  const rowMenu = useLibraryRowMenu(rowActions);
  const rowMenuItems = rowMenu.itemsOf;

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
      weight: phoneModified ? 65 : isMobile ? 100 : 56,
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
          <WideName
            name={name}
            folder={showFolder && !isMobile ? folderOf(row) : null}
          />
        ),
    };

    const sizeColumn: TableColumn<LibraryChild> = {
      kind: "data",
      field: "size",
      title: t("columns.size"),
      weight: 10,
      sortable,
      cell: (size) => (
        <Text font="main-ui-body" color="text-03" maxLines={1}>
          {size === null ? "" : formatBytes(size)}
        </Text>
      ),
    };

    return [
      {
        kind: "qualifier",
        content: "icon",
        icon: (row) =>
          row.kind === "folder"
            ? SvgFolder
            : libraryFileIcon(row.name, row.mime_type),
      },
      nameColumn,
      {
        kind: "data",
        field: "updated_at",
        id: "updated",
        title: t("columns.updated"),
        weight: phoneModified ? 35 : 26,
        sortable,
        cell: (updatedAt, row) => (
          <Text
            font="main-ui-body"
            color="text-03"
            maxLines={1}
            overflowTooltip
          >
            {isMobile ? modifiedLabel(updatedAt) : modifiedOf(row)}
          </Text>
        ),
      },
      ...(phoneModified ? [] : [sizeColumn]),
      {
        kind: "actions",
        // A phone has no Modified header, so it sorts from this popover.
        showSorting: sortable && isMobile,
        showColumnVisibility: false,
        rowButtons: onAskOnyx && !isMobile ? 2 : 1,
        cell: (row) => {
          const menu = rowMenuItems(row);
          if (menu.length === 0) return null;
          return (
            <Section
              flexDirection="row"
              justifyContent="end"
              gap={0}
              height="auto"
            >
              {!isMobile && onAskOnyx && row.kind === "file" && (
                <AskOnyxButton row={row} onAskOnyx={onAskOnyx} />
              )}
              <LibraryRowMenu row={row} items={menu} />
            </Section>
          );
        },
      },
    ];
  }, [
    folderOf,
    formatBytes,
    isMobile,
    modifiedLabel,
    modifiedOf,
    onAskOnyx,
    phoneModified,
    rowMenuItems,
    showFolder,
    sortable,
    t,
  ]);

  return (
    <LibraryRowMenuProvider value={rowMenu.state}>
      <Table
        key={isMobile ? "phone" : "wide"}
        label={label}
        appearance="list"
        revealControls
        items={items}
        columns={columns}
        // A phone shows the date and size under the name instead.
        initialColumnVisibility={
          isMobile && !phoneModified
            ? { updated: false, size: false }
            : undefined
        }
        getRowId={libraryRowKey}
        pageSize={pageSize}
        footer={hasRows ? { units: t("units") } : undefined}
        selectionBehavior="no-select"
        onRowClick={onOpen}
        onRowContextMenu={rowMenu.openAt}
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
    </LibraryRowMenuProvider>
  );
}
