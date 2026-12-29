"use client";
"use no memo";

import "@opal/components/table/styles.css";

import { useEffect, useId, useMemo } from "react";
import { flexRender } from "@tanstack/react-table";
import useDataTable, {
  toOnyxSortDirection,
} from "@opal/components/table/hooks/useDataTable";
import useColumnWidths from "@opal/components/table/hooks/useColumnWidths";
import useDraggableRows from "@opal/components/table/hooks/useDraggableRows";
import TableElement from "@opal/components/table/TableElement";
import TableHeader from "@opal/components/table/TableHeader";
import TableBody from "@opal/components/table/TableBody";
import TableRow from "@opal/components/table/TableRow";
import TableHead from "@opal/components/table/TableHead";
import TableCell from "@opal/components/table/TableCell";
import TableQualifier from "@opal/components/table/TableQualifier";
import QualifierContainer from "@opal/components/table/QualifierContainer";
import ActionsContainer from "@opal/components/table/ActionsContainer";
import DragOverlayRow from "@opal/components/table/DragOverlayRow";
import Footer from "@opal/components/table/Footer";
import { InputCheckbox } from "@opal/components";
import { TableSizeProvider } from "@opal/components/table/TableSizeContext";
import { ColumnVisibilityPopover } from "@opal/components/table/ColumnVisibilityPopover";
import { SortingPopover } from "@opal/components/table/ColumnSortabilityPopover";
import type { WidthConfig } from "@opal/components/table/hooks/useColumnWidths";
import type { ColumnDef } from "@tanstack/react-table";
import { cn } from "@opal/utils";
import { useOpalStrings } from "@opal/strings";
import { renderCell, resolveColumn } from "@opal/components/table/columns";
import type {
  DataTableProps as BaseDataTableProps,
  DataTableFooterConfig,
  TableColumn,
  OnyxColumnDef,
  OnyxDataColumn,
  OnyxQualifierColumn,
  OnyxActionsColumn,
} from "@opal/components/table/types";
import type { TableSize } from "@opal/components/table/TableSizeContext";

type SelectionBehavior = "no-select" | "single-select" | "multi-select";

/** The elements in a row that take their own clicks. */
const ROW_CONTROLS =
  'a[href], button, input, select, textarea, label, [role="button"], [role="link"], [role="checkbox"], [role="switch"], [role="menuitem"], [role="option"], [role="tab"]';

export type DataTableProps<TData> = BaseDataTableProps<TData> & {
  /** Row selection behavior. @default "no-select" */
  selectionBehavior?: SelectionBehavior;
};

interface ProcessedColumns<TData> {
  tanstackColumns: ColumnDef<TData, any>[];
  widthConfig: WidthConfig;
  qualifierColumn: OnyxQualifierColumn<TData> | null;
  /** Map from column ID → OnyxColumnDef for dispatch in render loops. */
  columnKindMap: Map<string, OnyxColumnDef<TData>>;
}

function processColumns<TData>(
  columnLiterals: TableColumn<TData>[],
  size: TableSize
): ProcessedColumns<TData> {
  const columns = columnLiterals.map((col) => resolveColumn(col));
  const tanstackColumns: ColumnDef<TData, any>[] = [];
  const fixedColumnIds = new Set<string>();
  const columnWeights: Record<string, number> = {};
  const columnMinWidths: Record<string, number> = {};
  const columnKindMap = new Map<string, OnyxColumnDef<TData>>();
  let qualifierColumn: OnyxQualifierColumn<TData> | null = null;
  let firstDataColumnSeen = false;

  for (const col of columns) {
    const resolvedWidth =
      typeof col.width === "function" ? col.width(size) : col.width;

    // Clone def to avoid mutating the caller's column definitions
    const clonedDef: ColumnDef<TData, any> = {
      ...col.def,
      id: col.id,
      size:
        "fixed" in resolvedWidth ? resolvedWidth.fixed : resolvedWidth.weight,
    };

    // First data column is never hideable
    if (col.kind === "data" && !firstDataColumnSeen) {
      firstDataColumnSeen = true;
      clonedDef.enableHiding = false;
    }

    tanstackColumns.push(clonedDef);

    const id = col.id;
    columnKindMap.set(id, col);

    if ("fixed" in resolvedWidth) {
      fixedColumnIds.add(id);
    } else {
      columnWeights[id] = resolvedWidth.weight;
      columnMinWidths[id] = resolvedWidth.minWidth ?? 50;
    }

    if (col.kind === "qualifier") qualifierColumn = col;
  }

  return {
    tanstackColumns,
    widthConfig: { fixedColumnIds, columnWeights, columnMinWidths },
    qualifierColumn,
    columnKindMap,
  };
}

/**
 * Config-driven table. Columns are plain literals told apart by `kind`, like
 * Dropdown items.
 *
 * @example
 * ```tsx
 * <Table
 *   items={members}
 *   getRowId={(m) => m.id}
 *   columns={[
 *     { kind: "qualifier", content: "icon", icon: () => SvgUser },
 *     { kind: "data", field: "name", title: "Name", weight: 23 },
 *     { kind: "data", field: "email", title: "Email", weight: 28 },
 *     { kind: "actions" },
 *   ]}
 *   footer={{}}
 * />
 * ```
 */
export function Table<TData>(props: DataTableProps<TData>) {
  const {
    items,
    columns,
    getRowId,
    label,
    pageSize,
    initialSorting,
    initialColumnVisibility,
    values,
    initialViewSelected,
    draggable,
    footer,
    size = 2.75,
    prominence = "primary",
    appearance = "cards",
    revealControls = false,
    selectionBehavior = "no-select",
    onSelectionChange,
    onRowClick,
    onRowContextMenu,
    canClickRow,
    getRowLabel,
    query,
    height,
    serverSide,
    emptyState,
    header = true,
  } = props;
  const strings = useOpalStrings();

  const footerConfig: DataTableFooterConfig | undefined =
    footer === true ? {} : footer || undefined;
  const effectivePageSize =
    pageSize === false
      ? Infinity
      : (pageSize ?? (footerConfig ? 10 : items.length));

  // Whether the qualifier column should exist in the DOM.
  // Derived from the column definitions: if a qualifier column exists with
  // content !== "checkbox", always show it. If content === "checkbox" (or no
  // qualifier column defined), show only for multi-select (checkboxes).
  const qualifierColDef = columns.find((c) => c.kind === "qualifier");
  const hasQualifierColumn =
    (qualifierColDef != null &&
      (qualifierColDef.content ?? "checkbox") !== "checkbox") ||
    selectionBehavior === "multi-select";

  const { tanstackColumns, widthConfig, qualifierColumn, columnKindMap } =
    useMemo(() => {
      const processed = processColumns(columns, size);
      if (!hasQualifierColumn) {
        return {
          ...processed,
          tanstackColumns: processed.tanstackColumns.filter(
            (c) => c.id !== "qualifier"
          ),
          widthConfig: {
            ...processed.widthConfig,
            fixedColumnIds: new Set(
              Array.from(processed.widthConfig.fixedColumnIds).filter(
                (id) => id !== "qualifier"
              )
            ),
          },
          qualifierColumn: null,
        };
      }
      return processed;
    }, [columns, size, hasQualifierColumn]);

  const {
    table,
    currentPage,
    totalPages,
    totalItems,
    setPage,
    pageSize: resolvedPageSize,
    selectionState,
    selectedCount,
    selectedRowIds,
    clearSelection,
    toggleAllPageRowsSelected,
    toggleAllRowsSelected,
    isAllPageRowsSelected,
    isAllRowsSelected,
    isViewingSelected,
    enterViewMode,
    exitViewMode,
  } = useDataTable({
    data: items,
    columns: tanstackColumns,
    pageSize: effectivePageSize,
    initialSorting,
    initialColumnVisibility,
    values,
    initialViewSelected,
    getRowId,
    // From the column definition: a hidden qualifier still limits selection.
    enableRowSelection:
      qualifierColDef?.kind === "qualifier" &&
      qualifierColDef.selectDisabledReason
        ? (row) => qualifierColDef.selectDisabledReason?.(row) == null
        : true,
    onSelectionChange,
    query,
    serverSide: serverSide
      ? {
          totalItems: serverSide.totalItems,
          onSortingChange: serverSide.onSortingChange,
          onPaginationChange: serverSide.onPaginationChange,
          onQueryChange: serverSide.onQueryChange,
          isLoading: serverSide.isLoading,
          enableSortingRemoval: serverSide.enableSortingRemoval,
        }
      : undefined,
  });

  const { containerRef, columnWidths, createResizeHandler } = useColumnWidths({
    headers: table.getHeaderGroups()[0]?.headers ?? [],
    ...widthConfig,
  });

  useEffect(() => {
    if (process.env.NODE_ENV !== "production" && serverSide && draggable) {
      console.warn(
        "DataTable: `draggable` is ignored when `serverSide` is enabled. " +
          "Drag-and-drop reordering is not supported with server-side pagination."
      );
    }
  }, [!!serverSide, !!draggable]);
  const effectiveDraggable = serverSide ? undefined : draggable;
  // Drag indexes come from the rows the query leaves visible, so hidden rows
  // keep their positions.
  const filteredRows = table.getFilteredRowModel().rows;
  const draggableData = useMemo(
    () => filteredRows.map((row) => row.original),
    [filteredRows]
  );
  const draggableReturn = useDraggableRows({
    data: draggableData,
    getRowId,
    enabled: !!effectiveDraggable && table.getState().sorting.length === 0,
    onReorder: effectiveDraggable?.onReorder,
  });

  const hasDraggable = !!effectiveDraggable;

  const isSelectable = selectionBehavior !== "no-select";
  const isMultiSelect = selectionBehavior === "multi-select";
  const showQualifierCheckbox = isSelectable;
  const radioName = useId();
  // One update: a clear and then a toggle would both read the selection of
  // this render, so a controlled table would get the old pick back.
  function pickOnly(rowId: string) {
    table.setRowSelection({ [rowId]: true });
  }

  const isServerLoading = !!serverSide?.isLoading;

  // Paging brings the footer, so the page controls are never missing.
  const showFooter = footerConfig !== undefined || totalPages > 1;

  function renderFooter(config: DataTableFooterConfig) {
    if (isSelectable && config.selectionSummary !== false) {
      return (
        <Footer
          mode="selection"
          multiSelect={isMultiSelect}
          selectionState={selectionState}
          selectedCount={selectedCount}
          onClear={
            config.onClear ??
            (() => {
              if (isViewingSelected) exitViewMode();
              clearSelection();
            })
          }
          onView={
            !serverSide
              ? isViewingSelected
                ? exitViewMode
                : enterViewMode
              : undefined
          }
          isViewingSelected={isViewingSelected}
          pageSize={resolvedPageSize}
          totalItems={totalItems}
          currentPage={currentPage}
          totalPages={totalPages}
          onPageChange={setPage}
          units={config.units}
        />
      );
    }

    // Summary mode (no-select only)
    const rangeStart =
      totalItems === 0
        ? 0
        : !isFinite(resolvedPageSize)
          ? 1
          : (currentPage - 1) * resolvedPageSize + 1;
    const rangeEnd = !isFinite(resolvedPageSize)
      ? totalItems
      : Math.min(currentPage * resolvedPageSize, totalItems);

    return (
      <Footer
        mode="summary"
        rangeStart={rangeStart}
        rangeEnd={rangeEnd}
        totalItems={totalItems}
        currentPage={currentPage}
        totalPages={totalPages}
        onPageChange={setPage}
        leftExtra={config.leftExtra}
        units={config.units}
      />
    );
  }

  return (
    <TableSizeProvider size={size}>
      <div>
        <div
          className={cn(
            "overflow-x-auto transition-opacity duration-150",
            isServerLoading && "opacity-50 pointer-events-none"
          )}
          ref={containerRef}
          style={{
            ...(height != null
              ? {
                  maxHeight:
                    typeof height === "number" ? `${height}px` : height,
                  overflowY: "auto" as const,
                }
              : undefined),
          }}
        >
          <TableElement
            aria-label={label}
            data-appearance={appearance}
            data-reveal-controls={revealControls || undefined}
            data-has-selection={selectedCount > 0 || undefined}
            selectionBehavior={selectionBehavior}
            width={
              Object.keys(columnWidths).length > 0
                ? Object.values(columnWidths).reduce((sum, w) => sum + w, 0)
                : undefined
            }
          >
            <colgroup>
              {table.getVisibleLeafColumns().map((col) => (
                <col
                  key={col.id}
                  style={
                    columnWidths[col.id] != null
                      ? { width: columnWidths[col.id] }
                      : undefined
                  }
                />
              ))}
            </colgroup>
            {header && (
              <TableHeader>
                {table.getHeaderGroups().map((headerGroup) => (
                  <TableRow key={headerGroup.id}>
                    {headerGroup.headers.map((header, headerIndex) => {
                      const colDef = columnKindMap.get(header.id);

                      // Qualifier header — select-all checkbox only for multi-select
                      if (colDef?.kind === "qualifier") {
                        return (
                          <QualifierContainer key={header.id} type="head">
                            {isMultiSelect && (
                              <InputCheckbox
                                aria-label={strings.selectAll}
                                disabled={
                                  selectedCount === 0 &&
                                  !table
                                    .getFilteredRowModel()
                                    .flatRows.some((row) => row.getCanSelect())
                                }
                                checked={isAllRowsSelected}
                                indeterminate={
                                  !isAllRowsSelected && selectedCount > 0
                                }
                                onCheckedChange={(checked) => {
                                  // Indeterminate → clear all; otherwise toggle normally
                                  if (!isAllRowsSelected && selectedCount > 0) {
                                    toggleAllRowsSelected(false);
                                  } else {
                                    toggleAllRowsSelected(checked);
                                  }
                                }}
                              />
                            )}
                          </QualifierContainer>
                        );
                      }

                      if (colDef?.kind === "actions") {
                        const actionsDef = colDef as OnyxActionsColumn<TData>;
                        return (
                          <ActionsContainer key={header.id} type="head">
                            {actionsDef.showColumnVisibility !== false && (
                              <ColumnVisibilityPopover
                                table={table}
                                columnVisibility={
                                  table.getState().columnVisibility
                                }
                              />
                            )}
                            {actionsDef.showSorting !== false && (
                              <SortingPopover
                                table={table}
                                sorting={table.getState().sorting}
                                footerText={actionsDef.sortingFooterText}
                              />
                            )}
                          </ActionsContainer>
                        );
                      }

                      const canSort = header.column.getCanSort();
                      const sortDir = header.column.getIsSorted();
                      const nextHeader = headerGroup.headers[headerIndex + 1];
                      const canResize =
                        header.column.getCanResize() &&
                        !!nextHeader &&
                        !widthConfig.fixedColumnIds.has(nextHeader.id);

                      const dataCol =
                        colDef?.kind === "data"
                          ? (colDef as OnyxDataColumn<TData>)
                          : null;

                      return (
                        <TableHead
                          key={header.id}
                          width={columnWidths[header.id]}
                          alignment={colDef?.alignment}
                          sorted={
                            canSort ? toOnyxSortDirection(sortDir) : undefined
                          }
                          onSort={
                            canSort
                              ? () => header.column.toggleSorting()
                              : undefined
                          }
                          icon={dataCol?.icon}
                          resizable={canResize}
                          onResizeStart={
                            canResize
                              ? createResizeHandler(header.id, nextHeader.id)
                              : undefined
                          }
                        >
                          {flexRender(
                            header.column.columnDef.header,
                            header.getContext()
                          )}
                        </TableHead>
                      );
                    })}
                  </TableRow>
                ))}
              </TableHeader>
            )}

            <TableBody
              dndSortable={hasDraggable ? draggableReturn : undefined}
              renderDragOverlay={
                hasDraggable
                  ? (activeId) => {
                      const row = table
                        .getRowModel()
                        .rows.find((r) => getRowId(r.original) === activeId);
                      if (!row) return null;
                      return (
                        <DragOverlayRow
                          row={row}
                          columnWidths={columnWidths}
                          columnKindMap={columnKindMap}
                          qualifierColumn={qualifierColumn}
                          isSelectable={isSelectable}
                          prominence={prominence}
                        />
                      );
                    }
                  : undefined
              }
            >
              {emptyState && table.getRowModel().rows.length === 0 && (
                <tr>
                  <td colSpan={table.getVisibleLeafColumns().length}>
                    {emptyState}
                  </td>
                </tr>
              )}
              {table.getRowModel().rows.map((row) => {
                const rowId = hasDraggable ? getRowId(row.original) : undefined;
                const rowClick =
                  onRowClick && (canClickRow?.(row.original) ?? true)
                    ? onRowClick
                    : undefined;

                return (
                  <TableRow
                    key={row.id}
                    sortableId={rowId}
                    prominence={prominence}
                    selected={row.getIsSelected()}
                    passive={
                      onRowClick !== undefined && !rowClick && !isSelectable
                    }
                    data-clickable={rowClick ? true : undefined}
                    tabIndex={rowClick ? 0 : undefined}
                    aria-label={
                      rowClick ? getRowLabel?.(row.original) : undefined
                    }
                    onKeyDown={(event) => {
                      if (
                        rowClick &&
                        event.currentTarget === event.target &&
                        (event.key === "Enter" || event.key === " ")
                      ) {
                        event.preventDefault();
                        rowClick(row.original);
                      }
                    }}
                    onContextMenu={
                      onRowContextMenu
                        ? (event) => {
                            // Content that a cell portals out keeps the
                            // browser's own menu.
                            if (
                              event.currentTarget.contains(
                                event.target as Element
                              )
                            )
                              onRowContextMenu(row.original, event);
                          }
                        : undefined
                    }
                    onClick={(event) => {
                      // A control in a cell acts on its own, and so does
                      // content that it portals out, such as its modal.
                      const target = event.target as Element;
                      const control = target.closest(ROW_CONTROLS);
                      if (
                        !event.currentTarget.contains(target) ||
                        (control !== null &&
                          event.currentTarget.contains(control))
                      ) {
                        return;
                      }
                      if (
                        hasDraggable &&
                        draggableReturn.wasDraggingRef.current
                      ) {
                        return;
                      }
                      if (rowClick) {
                        rowClick(row.original);
                      } else if (isSelectable && row.getCanSelect()) {
                        if (isMultiSelect) {
                          row.toggleSelected();
                        } else {
                          pickOnly(row.id);
                        }
                      }
                    }}
                  >
                    {row.getVisibleCells().map((cell) => {
                      const cellColDef = columnKindMap.get(cell.column.id);

                      if (cellColDef?.kind === "qualifier") {
                        const qDef = cellColDef as OnyxQualifierColumn<TData>;

                        return (
                          <QualifierContainer
                            key={cell.id}
                            type="cell"
                            onClick={(e) => e.stopPropagation()}
                          >
                            <TableQualifier
                              content={qDef.content}
                              icon={qDef.getContent?.(row.original)}
                              imageSrc={qDef.getImageSrc?.(row.original)}
                              imageAlt={qDef.getImageAlt?.(row.original)}
                              selectLabel={qDef.getSelectLabel?.(row.original)}
                              background={qDef.background}
                              avatar={qDef.avatar}
                              selectable={showQualifierCheckbox}
                              selectMode={isMultiSelect ? "checkbox" : "radio"}
                              radioName={radioName}
                              disabledReason={
                                showQualifierCheckbox
                                  ? (qDef.getSelectDisabledReason?.(
                                      row.original
                                    ) ?? undefined)
                                  : undefined
                              }
                              selected={
                                showQualifierCheckbox && row.getIsSelected()
                              }
                              onSelectChange={
                                showQualifierCheckbox
                                  ? (checked) => {
                                      if (isMultiSelect) {
                                        row.toggleSelected(checked);
                                      } else {
                                        pickOnly(row.id);
                                      }
                                    }
                                  : undefined
                              }
                            />
                          </QualifierContainer>
                        );
                      }

                      if (cellColDef?.kind === "actions") {
                        return (
                          <ActionsContainer
                            key={cell.id}
                            type="cell"
                            onClick={(e) => e.stopPropagation()}
                          >
                            {renderCell(cell)}
                          </ActionsContainer>
                        );
                      }

                      return (
                        <TableCell
                          key={cell.id}
                          data-column-id={cell.column.id}
                          alignment={
                            columnKindMap.get(cell.column.id)?.alignment
                          }
                          truncate={
                            (cellColDef?.kind === "data" ||
                              cellColDef?.kind === "display") &&
                            cellColDef.truncate
                          }
                        >
                          {renderCell(cell)}
                        </TableCell>
                      );
                    })}
                  </TableRow>
                );
              })}
            </TableBody>
          </TableElement>
        </div>

        {showFooter && renderFooter(footerConfig ?? {})}
      </div>
    </TableSizeProvider>
  );
}
