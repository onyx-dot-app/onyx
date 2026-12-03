"use client";

import { Button, Pagination, SelectButton } from "@opal/components";
import { Text } from "@opal/components";
import { useTableSize } from "@opal/components/table/TableSizeContext";
import { SvgEye, SvgXCircle } from "@opal/icons";
import { richNodes } from "@opal/utils";
import { useOpalStrings, type OpalStrings } from "@opal/strings";
import { Children, type ReactNode } from "react";

// ---------------------------------------------------------------------------
// Types
// ---------------------------------------------------------------------------

type SelectionState = "none" | "partial" | "all";

/**
 * Footer mode for tables with selectable rows.
 * Displays a selection message on the left (with optional view/clear actions)
 * and a `count`-type pagination on the right.
 */
interface FooterSelectionModeProps {
  mode: "selection";
  /** Whether the table supports selecting multiple rows. */
  multiSelect: boolean;
  /** Current selection state: `"none"`, `"partial"`, or `"all"`. */
  selectionState: SelectionState;
  /** Number of currently selected items. */
  selectedCount: number;
  /** Toggle view-filter on/off. */
  onView?: () => void;
  /** Whether the view-filter is currently active. */
  isViewingSelected?: boolean;
  /** Clears all selections. */
  onClear?: () => void;
  /** Show the selection count, hint and buttons. Off, the footer is the
   * summary footer: the range at the start and the pages at the end.
   * @default true */
  selectionSummary?: boolean;
  /** Number of items displayed per page. */
  pageSize: number;
  /** Total number of items across all pages. */
  totalItems: number;
  /** The 1-based current page number. */
  currentPage: number;
  /** Total number of pages. */
  totalPages: number;
  /** Called when the user navigates to a different page. */
  onPageChange: (page: number) => void;
  /** Unit label for count pagination. @default "items" */
  units?: string;
}

/**
 * Footer mode for read-only tables (no row selection).
 * Displays "Showing X~Y of Z" on the left and a `list`-type pagination
 * on the right.
 */
interface FooterSummaryModeProps {
  mode: "summary";
  /** First item number in the current page (e.g. `1`). */
  rangeStart: number;
  /** Last item number in the current page (e.g. `25`). */
  rangeEnd: number;
  /** Total number of items across all pages. */
  totalItems: number;
  /** The 1-based current page number. */
  currentPage: number;
  /** Total number of pages. */
  totalPages: number;
  /** Called when the user navigates to a different page. */
  onPageChange: (page: number) => void;
  /** Optional extra element rendered after the summary text (e.g. a download icon). */
  leftExtra?: ReactNode;
  /** Unit label for the summary text, e.g. "users". */
  units?: string;
}

/**
 * Discriminated union of footer modes.
 * Use `mode: "selection"` for tables with selectable rows, or
 * `mode: "summary"` for read-only tables.
 */
export type FooterProps = FooterSelectionModeProps | FooterSummaryModeProps;

// ---------------------------------------------------------------------------
// Footer
// ---------------------------------------------------------------------------

function getSelectionMessage(
  state: SelectionState,
  multi: boolean,
  count: number,
  isViewingSelected: boolean,
  strings: OpalStrings
): string {
  if (state === "none" && !isViewingSelected) {
    return multi
      ? strings.selectItemsToContinue
      : strings.selectAnItemToContinue;
  }
  if (!multi) return strings.singleItemSelected;
  return strings.selectedItemCount(count);
}

/**
 * Table footer combining status information on the left with pagination on the
 * right. Use `mode: "selection"` for tables with selectable rows, or
 * `mode: "summary"` for read-only tables.
 */
export default function Footer(props: FooterProps) {
  const resolvedSize = useTableSize();
  const isSmall = resolvedSize === 2.25;
  // A selection table whose page shows the count itself has the summary
  // footer, so every table reads the same: the range at the start, the
  // pages at the end.
  const summary =
    props.mode === "summary"
      ? props
      : props.selectionSummary === false
        ? {
            rangeStart:
              props.totalItems === 0
                ? 0
                : isFinite(props.pageSize)
                  ? (props.currentPage - 1) * props.pageSize + 1
                  : 1,
            rangeEnd: Math.min(
              props.currentPage * props.pageSize,
              props.totalItems
            ),
            totalItems: props.totalItems,
            units: props.units,
            leftExtra: undefined,
          }
        : null;
  return (
    <div
      className="table-footer flex w-full items-center justify-between border-t border-border-01"
      data-size={resolvedSize}
    >
      {/* Left side */}
      <div className="flex items-center gap-1 px-1">
        {summary ? (
          <>
            <SummaryLeft
              rangeStart={summary.rangeStart}
              rangeEnd={summary.rangeEnd}
              totalItems={summary.totalItems}
              units={summary.units}
              isSmall={isSmall}
            />
            {summary.leftExtra}
          </>
        ) : (
          props.mode === "selection" && (
            <SelectionLeft
              selectionState={props.selectionState}
              multiSelect={props.multiSelect}
              selectedCount={props.selectedCount}
              onView={props.onView}
              isViewingSelected={props.isViewingSelected}
              onClear={props.onClear}
              isSmall={isSmall}
            />
          )
        )}
      </div>

      {/* Right side */}
      <div className="flex items-center gap-2 px-1 py-2">
        {summary ? (
          <Pagination
            currentPage={props.currentPage}
            totalPages={props.totalPages}
            onChange={props.onPageChange}
            size={isSmall ? "md" : "lg"}
          />
        ) : (
          props.mode === "selection" && (
            <Pagination
              variant="count"
              pageSize={props.pageSize}
              totalItems={props.totalItems}
              currentPage={props.currentPage}
              totalPages={props.totalPages}
              onChange={props.onPageChange}
              units={props.units}
              size={isSmall ? "sm" : "md"}
            />
          )
        )}
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Footer — left-side content
// ---------------------------------------------------------------------------

interface SelectionLeftProps {
  selectionState: SelectionState;
  multiSelect: boolean;
  selectedCount: number;
  onView?: () => void;
  isViewingSelected?: boolean;
  onClear?: () => void;
  isSmall: boolean;
}

function SelectionLeft({
  selectionState,
  multiSelect,
  selectedCount,
  onView,
  isViewingSelected = false,
  onClear,
  isSmall,
}: SelectionLeftProps) {
  const strings = useOpalStrings();
  const message = getSelectionMessage(
    selectionState,
    multiSelect,
    selectedCount,
    isViewingSelected,
    strings
  );
  const hasSelection = selectionState !== "none";
  // Show buttons when items are selected OR when the view filter is active
  const showActions = hasSelection || isViewingSelected;

  return (
    <div className="flex flex-row gap-1 items-center justify-center w-fit shrink-0 h-fit px-1">
      {isSmall ? (
        <Text
          font={hasSelection ? "secondary-action" : "secondary-body"}
          color="text-03"
        >
          {message}
        </Text>
      ) : (
        <Text
          font={hasSelection ? "main-ui-body" : "main-ui-muted"}
          color="text-03"
        >
          {message}
        </Text>
      )}

      {showActions && (
        <div className="flex flex-row items-center w-fit shrink-0 h-fit">
          {onView && (
            <SelectButton
              icon={SvgEye}
              state={isViewingSelected ? "selected" : "empty"}
              onClick={onView}
              tooltip={strings.viewSelected}
              size={isSmall ? "sm" : "md"}
            />
          )}
          {onClear && (
            <Button
              icon={SvgXCircle}
              onClick={onClear}
              tooltip={strings.deselectAll}
              size={isSmall ? "sm" : "md"}
              prominence="tertiary"
            />
          )}
        </div>
      )}
    </div>
  );
}

interface SummaryLeftProps {
  rangeStart: number;
  rangeEnd: number;
  totalItems: number;
  units?: string;
  isSmall: boolean;
}

function SummaryLeft({
  rangeStart,
  rangeEnd,
  totalItems,
  units,
  isSmall,
}: SummaryLeftProps) {
  const strings = useOpalStrings();
  const suffix = units ? ` ${units}` : "";
  const font = isSmall ? "secondary-body" : "main-ui-body";
  // One text run, so words keep normal spacing. The range is an LTR isolate
  // so "1–10" keeps its digit order in RTL copy.
  const summary = strings.showing(
    <bdi dir="ltr">
      {`${strings.formatNumber(rangeStart)}–${strings.formatNumber(rangeEnd)}`}
    </bdi>,
    `${strings.formatNumber(totalItems)}${suffix}`
  );
  return (
    <div className="flex flex-row items-center w-fit h-fit px-1">
      <Text font={font} color="text-03">
        {richNodes(Children.toArray(summary))}
      </Text>
    </div>
  );
}
