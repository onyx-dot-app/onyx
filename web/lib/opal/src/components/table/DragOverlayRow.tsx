import { memo } from "react";
import type { Row } from "@tanstack/react-table";
import { renderCell } from "@opal/components/table/columns";
import TableRow, {
  type TableProminence,
} from "@opal/components/table/TableRow";
import TableCell from "@opal/components/table/TableCell";
import QualifierContainer from "@opal/components/table/QualifierContainer";
import TableQualifier from "@opal/components/table/TableQualifier";
import ActionsContainer from "@opal/components/table/ActionsContainer";
import type {
  OnyxColumnDef,
  OnyxQualifierColumn,
} from "@opal/components/table/types";

interface DragOverlayRowProps<TData> {
  row: Row<TData>;
  columnWidths?: Record<string, number>;
  columnKindMap?: Map<string, OnyxColumnDef<TData>>;
  qualifierColumn?: OnyxQualifierColumn<TData> | null;
  isSelectable?: boolean;
  /** The table's row surface, so the preview matches the dragged row. */
  prominence?: TableProminence;
}

function DragOverlayRowInner<TData>({
  row,
  columnWidths,
  columnKindMap,
  qualifierColumn,
  isSelectable = false,
  prominence,
}: DragOverlayRowProps<TData>) {
  const tableWidth = columnWidths
    ? Object.values(columnWidths).reduce((sum, w) => sum + w, 0)
    : undefined;

  return (
    <table
      className="border-collapse"
      style={{
        tableLayout: "fixed",
        ...(tableWidth != null ? { width: tableWidth } : { minWidth: "100%" }),
      }}
    >
      {columnWidths && (
        <colgroup>
          {row.getVisibleCells().map((cell) => (
            <col
              key={cell.column.id}
              style={{ width: columnWidths[cell.column.id] }}
            />
          ))}
        </colgroup>
      )}
      <tbody>
        <TableRow prominence={prominence} selected={row.getIsSelected()}>
          {row.getVisibleCells().map((cell) => {
            const colDef = columnKindMap?.get(cell.column.id);

            if (colDef?.kind === "qualifier" && qualifierColumn) {
              return (
                <QualifierContainer key={cell.id} type="cell">
                  <TableQualifier
                    content={qualifierColumn.content}
                    icon={qualifierColumn.getContent?.(row.original)}
                    imageSrc={qualifierColumn.getImageSrc?.(row.original)}
                    imageAlt={qualifierColumn.getImageAlt?.(row.original)}
                    background={qualifierColumn.background}
                    avatar={qualifierColumn.avatar}
                    selectable={isSelectable}
                    selected={isSelectable && row.getIsSelected()}
                  />
                </QualifierContainer>
              );
            }

            if (colDef?.kind === "actions") {
              return (
                <ActionsContainer key={cell.id} type="cell">
                  {renderCell(cell)}
                </ActionsContainer>
              );
            }

            return (
              <TableCell
                key={cell.id}
                alignment={colDef?.alignment}
                truncate={
                  (colDef?.kind === "data" || colDef?.kind === "display") &&
                  colDef.truncate
                }
              >
                {renderCell(cell)}
              </TableCell>
            );
          })}
        </TableRow>
      </tbody>
    </table>
  );
}

const DragOverlayRow = memo(DragOverlayRowInner) as typeof DragOverlayRowInner;

export default DragOverlayRow;
export type { DragOverlayRowProps };
