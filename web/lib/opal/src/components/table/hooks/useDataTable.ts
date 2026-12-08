"use client";
"use no memo";

import { useState, useMemo } from "react";
import {
  useReactTable,
  getCoreRowModel,
  getSortedRowModel,
  getPaginationRowModel,
  getFilteredRowModel,
  type Table,
  type ColumnDef,
  type RowData,
  type SortingState,
  type RowSelectionState,
  type ColumnSizingState,
  type PaginationState,
  type ColumnResizeMode,
  type TableOptions,
  type VisibilityState,
  type Updater,
} from "@tanstack/react-table";

// ---------------------------------------------------------------------------
// Exported types
// ---------------------------------------------------------------------------

export type OnyxSortDirection = "none" | "ascending" | "descending";
export type OnyxSelectionState = "none" | "partial" | "all";

// ---------------------------------------------------------------------------
// Exported utility
// ---------------------------------------------------------------------------

/**
 * Convert a TanStack sort direction to an Onyx sort direction string.
 *
 * This is a **named export** (not on the return object) because it is used
 * statically inside JSX header loops, not tied to hook state.
 */
export function toOnyxSortDirection(
  dir: false | "asc" | "desc"
): OnyxSortDirection {
  if (dir === "asc") return "ascending";
  if (dir === "desc") return "descending";
  return "none";
}

// ---------------------------------------------------------------------------
// Global filter value (combines view-mode + text search)
// ---------------------------------------------------------------------------

interface GlobalFilterValue {
  selectedIds: Set<string> | null;
  searchTerm: string;
}

// ---------------------------------------------------------------------------
// Hook options & return types
// ---------------------------------------------------------------------------

/** Keys managed internally — callers cannot override these via `tableOptions`. */
type ManagedKeys =
  | "data"
  | "columns"
  | "state"
  | "onSortingChange"
  | "onRowSelectionChange"
  | "onColumnSizingChange"
  | "onColumnVisibilityChange"
  | "onPaginationChange"
  | "onGlobalFilterChange"
  | "getCoreRowModel"
  | "getSortedRowModel"
  | "getPaginationRowModel"
  | "getFilteredRowModel"
  | "globalFilterFn"
  | "columnResizeMode"
  | "enableRowSelection"
  | "enableColumnResizing"
  | "getRowId";

/**
 * Options accepted by {@link useDataTable}.
 *
 * Only `data` and `columns` are required — everything else has sensible defaults.
 */
interface UseDataTableOptions<TData extends RowData> {
  /** The row data array. */
  data: TData[];
  /** TanStack column definitions. */
  columns: ColumnDef<TData, any>[];
  /** Rows per page. Set `Infinity` to disable pagination. @default 10 */
  pageSize?: number;
  /** Whether rows can be selected, for all rows or per row. @default true */
  enableRowSelection?: boolean | ((row: TData) => boolean);
  /** Whether columns can be resized. @default true */
  enableColumnResizing?: boolean;
  /** Stable row identity function. TanStack tracks selection by ID instead of array index. */
  getRowId: TableOptions<TData>["getRowId"];
  /** Resize strategy. @default "onChange" */
  columnResizeMode?: ColumnResizeMode;
  /** Initial sorting state. @default [] */
  initialSorting?: SortingState;
  /** Initial column visibility state. @default {} */
  initialColumnVisibility?: VisibilityState;
  /** The selected row IDs. Given, the selection is controlled; left out, the hook keeps its own. */
  values?: ReadonlySet<string>;
  /** When true AND `values` is non-empty at mount, start in view-selected mode (filtered to selected rows). @default false */
  initialViewSelected?: boolean;
  /** Called with the next selection. */
  onSelectionChange?: (values: ReadonlySet<string>) => void;
  /** Filters rows to those containing it in any accessor column value (case-insensitive). */
  query?: string;
  /** Server-side configuration. When provided, enables manual pagination/sorting/filtering. */
  serverSide?: {
    totalItems: number;
    onSortingChange: (sorting: SortingState) => void;
    onPaginationChange: (pageIndex: number, pageSize: number) => void;
  };
  /** Escape-hatch: extra options spread into `useReactTable`. Managed keys are excluded. */
  tableOptions?: Partial<Omit<TableOptions<TData>, ManagedKeys>>;
}

/**
 * Values returned by {@link useDataTable}.
 */
interface UseDataTableReturn<TData extends RowData> {
  /** Full TanStack table instance for rendering. */
  table: Table<TData>;

  // Pagination (1-based, matching Onyx Footer)
  /** Current page number (1-based). */
  currentPage: number;
  /** Total number of pages. */
  totalPages: number;
  /** Total number of rows. */
  totalItems: number;
  /** Rows per page. */
  pageSize: number;
  /** Navigate to a page (1-based, clamped to valid range). */
  setPage: (page: number) => void;
  /** Whether pagination is active (pageSize is finite). */
  isPaginated: boolean;

  // Selection (pre-computed for Onyx Footer)
  /** Aggregate selection state for the current page. */
  selectionState: OnyxSelectionState;
  /** Number of selected rows. */
  selectedCount: number;
  /** Whether every row on the current page is selected. */
  isAllPageRowsSelected: boolean;
  /** IDs of currently selected rows (derived from `getRowId`). */
  selectedRowIds: string[];
  /** Deselect all rows. */
  clearSelection: () => void;
  /** Select or deselect all rows on the current page. */
  toggleAllPageRowsSelected: (selected: boolean) => void;
  /** Select or deselect all rows across all pages. */
  toggleAllRowsSelected: (selected: boolean) => void;
  /** Whether every row across all pages is selected. */
  isAllRowsSelected: boolean;

  // View-mode (filter to selected rows)
  /** Whether the table is currently filtered to show only selected rows. */
  isViewingSelected: boolean;
  /** Enter view mode — freeze the current selection as a filter. */
  enterViewMode: () => void;
  /** Exit view mode — remove the selection filter. */
  exitViewMode: () => void;
}

// ---------------------------------------------------------------------------
// Hook
// ---------------------------------------------------------------------------

/**
 * Wraps TanStack `useReactTable` with Onyx-specific defaults and derived
 * state so that consumers only need to provide `data` + `columns`.
 *
 * @example
 * ```tsx
 * const {
 *   table, currentPage, totalPages, setPage, pageSize,
 *   selectionState, selectedCount, clearSelection,
 * } = useDataTable({ data: rows, columns });
 * ```
 */
export default function useDataTable<TData extends RowData>(
  options: UseDataTableOptions<TData>
): UseDataTableReturn<TData> {
  const {
    data,
    columns,
    pageSize: pageSizeOption = 10,
    enableRowSelection = true,
    enableColumnResizing = true,
    columnResizeMode = "onChange",
    initialSorting = [],
    initialColumnVisibility = {},
    values,
    initialViewSelected = false,
    getRowId,
    onSelectionChange,
    query,
    serverSide,
    tableOptions,
  } = options;

  const isServerSide = !!serverSide;

  // ---- internal state -----------------------------------------------------
  const [sorting, setSorting] = useState<SortingState>(initialSorting);
  // Controlled when `values` is given: TanStack reads the selection from it
  // and every change goes out through `onSelectionChange`.
  const isControlled = values !== undefined;
  const [ownRowSelection, setOwnRowSelection] = useState<RowSelectionState>({});
  const rowSelection = useMemo<RowSelectionState>(
    () =>
      isControlled
        ? Object.fromEntries(Array.from(values, (id) => [id, true]))
        : ownRowSelection,
    [isControlled, values, ownRowSelection]
  );
  const [columnSizing, setColumnSizing] = useState<ColumnSizingState>({});
  const [columnVisibility, setColumnVisibility] = useState<VisibilityState>(
    initialColumnVisibility
  );
  const [pagination, setPaginationState] = useState<PaginationState>({
    pageIndex: 0,
    pageSize: pageSizeOption,
  });
  /** Combined global filter: view-mode (selected IDs) + text search. */
  const [globalFilter, setGlobalFilter] = useState<GlobalFilterValue>(() => ({
    selectedIds:
      initialViewSelected && values !== undefined && values.size > 0
        ? new Set(values)
        : null,
    searchTerm: isServerSide ? "" : (query ?? ""),
  }));

  // Server-side, the table's own page changes go out to the server.
  const setPagination = (updater: Updater<PaginationState>) => {
    const next = typeof updater === "function" ? updater(pagination) : updater;
    setPaginationState(next);
    if (
      serverSide &&
      (next.pageIndex !== pagination.pageIndex ||
        next.pageSize !== pagination.pageSize)
    ) {
      serverSide.onPaginationChange(next.pageIndex, next.pageSize);
    }
  };

  const setRowSelection = (updater: Updater<RowSelectionState>) => {
    const next =
      typeof updater === "function" ? updater(rowSelection) : updater;
    const nextIds = new Set(Object.keys(next));
    if (!isControlled) setOwnRowSelection(next);
    onSelectionChange?.(nextIds);
    // In view-selected mode a deselected row leaves the visible set at once.
    const viewIds = globalFilter.selectedIds;
    if (!isServerSide && viewIds != null) {
      const kept = new Set(Array.from(viewIds).filter((id) => nextIds.has(id)));
      if (kept.size !== viewIds.size) {
        setGlobalFilter((prev) => ({ ...prev, selectedIds: kept }));
      }
    }
  };

  // ---- reset the page when the page size prop changes ----------------------
  const [prevPageSize, setPrevPageSize] = useState(pageSizeOption);
  if (prevPageSize !== pageSizeOption) {
    setPrevPageSize(pageSizeOption);
    setPaginationState((prev) => ({
      ...prev,
      pageSize: pageSizeOption,
      pageIndex: 0,
    }));
  }

  // ---- follow the query prop -----------------------------------------------
  // Client-side, entering a search saves the page and starts at the first
  // one; clearing it restores the saved page. Server-side, a new query
  // starts at the first page.
  const [prevQuery, setPrevQuery] = useState(query);
  const [preSearchPage, setPreSearchPage] = useState(0);
  if (prevQuery !== query) {
    setPrevQuery(query);
    const term = query ?? "";
    if (isServerSide) {
      setPaginationState((p) => ({ ...p, pageIndex: 0 }));
    } else {
      const wasSearching = !!globalFilter.searchTerm;
      if (!wasSearching && term) {
        setPreSearchPage(pagination.pageIndex);
        setPaginationState((p) => ({ ...p, pageIndex: 0 }));
      } else if (wasSearching && !term) {
        setPaginationState((p) => ({ ...p, pageIndex: preSearchPage }));
      }
      setGlobalFilter((prev) => ({ ...prev, searchTerm: term }));
    }
  }

  // The view shows only rows still selected, also when the caller's
  // `values` drop one.
  const tableGlobalFilter = useMemo<GlobalFilterValue>(() => {
    const viewIds = globalFilter.selectedIds;
    if (viewIds == null) return globalFilter;
    const kept = new Set(
      Array.from(viewIds).filter((id) => rowSelection[id] === true)
    );
    return kept.size === viewIds.size
      ? globalFilter
      : { ...globalFilter, selectedIds: kept };
  }, [globalFilter, rowSelection]);

  // ---- TanStack table instance --------------------------------------------
  const serverPageCount = isServerSide
    ? isFinite(pagination.pageSize) && pagination.pageSize > 0
      ? Math.ceil((serverSide!.totalItems || 0) / pagination.pageSize)
      : 1
    : undefined;

  const tableOpts: TableOptions<TData> = {
    data,
    columns,
    getRowId,
    state: {
      sorting,
      rowSelection,
      columnSizing,
      columnVisibility,
      pagination,
      globalFilter: isServerSide ? undefined : tableGlobalFilter,
    },
    onSortingChange: serverSide
      ? (updater) => {
          const next =
            typeof updater === "function" ? updater(sorting) : updater;
          setSorting(next);
          serverSide.onSortingChange(next);
          setPagination((p) => ({ ...p, pageIndex: 0 }));
        }
      : setSorting,
    onRowSelectionChange: setRowSelection,
    onColumnSizingChange: setColumnSizing,
    onColumnVisibilityChange: setColumnVisibility,
    onPaginationChange: setPagination,
    getCoreRowModel: getCoreRowModel(),
    // We manage page resets explicitly (search enter/clear, view mode,
    // pageSize change) so disable TanStack's auto-reset which would
    // clobber our restored page index when the filter changes.
    autoResetPageIndex: false,
    columnResizeMode,
    enableRowSelection:
      typeof enableRowSelection === "function"
        ? (row) => enableRowSelection(row.original)
        : enableRowSelection,
    enableColumnResizing,
    ...tableOptions,
  };

  if (isServerSide) {
    tableOpts.manualPagination = true;
    tableOpts.manualSorting = true;
    tableOpts.manualFiltering = true;
    tableOpts.pageCount = serverPageCount;
  } else {
    tableOpts.onGlobalFilterChange = setGlobalFilter;
    tableOpts.getSortedRowModel = getSortedRowModel();
    // An Infinity page size means no pagination. TanStack would start the page
    // at 0 * Infinity = NaN and slice every row away.
    if (isFinite(pagination.pageSize)) {
      tableOpts.getPaginationRowModel = getPaginationRowModel();
    }
    tableOpts.getFilteredRowModel = getFilteredRowModel();
    tableOpts.globalFilterFn = (
      row,
      _columnId,
      filterValue: GlobalFilterValue
    ) => {
      // View-mode filter (selected IDs)
      if (
        filterValue.selectedIds != null &&
        !filterValue.selectedIds.has(row.id)
      ) {
        return false;
      }
      // Text search filter
      if (filterValue.searchTerm) {
        const term = filterValue.searchTerm.toLowerCase();
        return row.getAllCells().some((cell) => {
          const value = cell.getValue();
          if (value == null) return false;
          return String(value).toLowerCase().includes(term);
        });
      }
      return true;
    };
  }

  const table = useReactTable(tableOpts);

  // ---- derived values -----------------------------------------------------
  const isAllPageRowsSelected = table.getIsAllPageRowsSelected();
  const isSomePageRowsSelected = table.getIsSomePageRowsSelected();

  const selectionState: OnyxSelectionState = isAllPageRowsSelected
    ? "all"
    : isSomePageRowsSelected
      ? "partial"
      : "none";

  const selectedRowIds = useMemo(
    () => Object.keys(rowSelection),
    [rowSelection]
  );
  const selectedCount = selectedRowIds.length;
  const totalPages = Math.max(1, table.getPageCount());
  const currentPage = pagination.pageIndex + 1;

  // Rows can shrink under the current page, for example when a caller
  // filters `data` by its own search: go back to the last page there is.
  if (!isServerSide && pagination.pageIndex >= totalPages) {
    setPaginationState({ ...pagination, pageIndex: totalPages - 1 });
  }
  const hasActiveFilter =
    !isServerSide &&
    (globalFilter.selectedIds != null || !!globalFilter.searchTerm);
  const totalItems = isServerSide
    ? serverSide!.totalItems
    : hasActiveFilter
      ? table.getPrePaginationRowModel().rows.length
      : data.length;
  const isPaginated = isFinite(pagination.pageSize);

  // ---- actions ------------------------------------------------------------
  const setPage = (page: number) => {
    const clamped = Math.max(1, Math.min(page, totalPages));
    setPagination((prev) => ({ ...prev, pageIndex: clamped - 1 }));
  };

  const clearSelection = () => {
    table.resetRowSelection();
  };

  const toggleAllPageRowsSelected = (selected: boolean) => {
    table.toggleAllPageRowsSelected(selected);
  };

  // TODO (@raunakab): In server-side mode, these only operate on the loaded
  // page data, not all rows across all pages. TanStack can't select rows it
  // doesn't have. Fixing this requires a server-side callback (e.g.
  // `onSelectAll`) and a `totalItems`-aware selection model.
  const toggleAllRowsSelected = (selected: boolean) => {
    table.toggleAllRowsSelected(selected);
  };

  const isAllRowsSelected = table.getIsAllRowsSelected();

  // ---- view mode (filter to selected rows) --------------------------------
  const isViewingSelected = globalFilter.selectedIds != null;

  const enterViewMode = () => {
    if (isServerSide) return;
    if (selectedRowIds.length > 0) {
      setGlobalFilter((prev) => ({
        ...prev,
        selectedIds: new Set(selectedRowIds),
      }));
      setPagination((prev) => ({ ...prev, pageIndex: 0 }));
    }
  };

  const exitViewMode = () => {
    if (isServerSide) return;
    setGlobalFilter((prev) => ({ ...prev, selectedIds: null }));
    setPagination((prev) => ({ ...prev, pageIndex: 0 }));
  };

  return {
    table,
    currentPage,
    totalPages,
    totalItems,
    pageSize: pagination.pageSize,
    setPage,
    isPaginated,
    selectionState,
    selectedCount,
    selectedRowIds,
    isAllPageRowsSelected,
    isAllRowsSelected,
    clearSelection,
    toggleAllPageRowsSelected,
    toggleAllRowsSelected,
    isViewingSelected,
    enterViewMode,
    exitViewMode,
  };
}
