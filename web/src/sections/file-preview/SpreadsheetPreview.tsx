"use client";

import {
  useMemo,
  useState,
  type ClipboardEvent,
  type KeyboardEvent,
  type MouseEvent,
} from "react";
import { useDirection } from "@radix-ui/react-direction";
import { useTranslations } from "next-intl";
import { Tabs, Text } from "@opal/components";
import { Section } from "@opal/layouts";
import { cn } from "@opal/utils";
import { stripBidiControls } from "@onyx-ai/shared/utils";
import { parseCsv, SPREADSHEET_PREVIEW_LIMITS } from "@/lib/csv";
import type { SpreadsheetSheet } from "@/lib/types";

// The row headers (1, 2, …) and the column headers (A, B, …) frame the grid
// as in a spreadsheet app. Both stay in view while the cells scroll.
const HEADING_CLASS =
  "border-b border-e border-border-02 bg-background-neutral-02 px-2 text-center align-middle select-none";
const ROW_HEADING_CLASS = cn(HEADING_CLASS, "sticky start-0 z-10 min-w-10");
const CELL_CLASS =
  "h-6 border-b border-e border-border-01 px-2 align-middle whitespace-nowrap cursor-cell";
const CELL_TEXT_CLASS = "max-w-80 min-w-16 overflow-hidden text-ellipsis";
const SELECTED_HEADING_CLASS = "bg-action-selection-01";
// A short sheet shows blank rows below its data, as a spreadsheet app does.
const MIN_SHOWN_ROWS = 40;

const NUMBER =
  /^[-+]?[$€£¥]?(?:\d{1,3}(?:,\d{3})+|\d+)?(?:\.\d+)?(?:e[-+]?\d+)?%?$/i;
const DATE = /^\d{4}-\d{2}-\d{2}(?: \d{2}:\d{2}(?::\d{2})?)?$/;

/**
 * Scrolls the grid, and only the grid, until the cell is clear of the frozen
 * headings. `scrollIntoView` would scroll the page around the grid too.
 */
function revealCell(grid: HTMLElement, row: number, column: number) {
  const target = grid.querySelector(`[data-cell="${row}:${column}"]`);
  const corner = grid.querySelector("[data-corner]");
  if (!target || !corner) return;
  const box = grid.getBoundingClientRect();
  const cell = target.getBoundingClientRect();
  const frozen = corner.getBoundingClientRect();
  const head = grid.querySelector("thead")?.getBoundingClientRect();
  const top = row === 0 ? box.top : (head?.bottom ?? box.top);
  if (cell.top < top) grid.scrollTop -= top - cell.top;
  else if (cell.bottom > box.bottom) grid.scrollTop += cell.bottom - box.bottom;
  // The row numbers sit at the start edge, on the left or right.
  const atLeft = frozen.left - box.left < box.right - frozen.right;
  const left = atLeft ? frozen.right : box.left;
  const right = atLeft ? box.right : frozen.left;
  if (cell.left < left) grid.scrollLeft -= left - cell.left;
  else if (cell.right > right) grid.scrollLeft += cell.right - right;
}

/** 0 → A, 25 → Z, 26 → AA. */
export function columnLetter(index: number): string {
  let letter = "";
  for (let rest = index + 1; rest > 0; rest = Math.floor((rest - 1) / 26)) {
    letter = String.fromCharCode(65 + ((rest - 1) % 26)) + letter;
  }
  return letter;
}

/** "B2" → { row: 1, column: 1 }; null for text that is not an address. */
export function cellPosition(address: string): Cell | null {
  const match = /^([A-Z]+)(\d+)$/.exec(address);
  if (!match?.[1] || !match[2]) return null;
  let column = 0;
  for (const letter of match[1])
    column = column * 26 + letter.charCodeAt(0) - 64;
  const row = Number(match[2]);
  return row > 0 ? { row: row - 1, column: column - 1 } : null;
}

/** A workbook date at midnight shows as the date alone. */
export function displayValue(cell: string): string {
  return DATE.test(cell) ? cell.replace(/ 00:00(?::00)?$/, "") : cell;
}

/** Numbers and dates align to the end of the cell, text to the start. */
export function alignsEnd(cell: string): boolean {
  return /\d/.test(cell) && (NUMBER.test(cell) || DATE.test(cell));
}

interface Cell {
  row: number;
  column: number;
}

interface SpreadsheetPreviewProps {
  // A CSV file is one sheet; the server parses a workbook into its sheets
  sheets: SpreadsheetSheet[];
  // `page`: a card that fills its host; `frame`: a card in a preview frame
  variant?: "frame" | "page";
}

/**
 * Sheets as a spreadsheet grid: column letters, row numbers, a frozen first
 * row, one line per cell, a cell address and value bar for the selected
 * cell (the formula of a formula cell), and sheet tabs. Each sheet's CSV parses (RFC 4180) within
 * `SPREADSHEET_PREVIEW_LIMITS`; a cut or malformed sheet says so.
 */
export function SpreadsheetPreview({
  sheets,
  variant = "frame",
}: SpreadsheetPreviewProps) {
  const page = variant === "page";
  const t = useTranslations("chat.filePreview");
  const [selected, setSelected] = useState(0);
  const [cell, setCell] = useState<Cell>({ row: 0, column: 0 });
  // In a right-to-left layout the next column is on the left.
  const forward = useDirection() === "rtl" ? -1 : 1;
  const sheet = sheets[selected] ?? sheets[0];
  const parsed = useMemo(() => {
    if (!sheet)
      return { rows: [], columns: 0, truncated: false, malformed: false };
    try {
      const { rows, truncated } = parseCsv(
        sheet.csv,
        SPREADSHEET_PREVIEW_LIMITS
      );
      // A formula cell with no stored value can lie past the last value.
      let columns = Math.max(0, ...rows.map((row) => row.length));
      let partial = truncated || sheet.truncated;
      // Rows past a cut have values that the preview does not hold, so a
      // formula there must not bring them back as empty rows.
      const maxRows = partial
        ? rows.length
        : SPREADSHEET_PREVIEW_LIMITS.maxRows;
      for (const address of Object.keys(sheet.formulas ?? {})) {
        const position = cellPosition(address);
        if (!position) continue;
        if (
          position.row >= maxRows ||
          position.column >= SPREADSHEET_PREVIEW_LIMITS.maxColumns
        ) {
          partial = true;
          continue;
        }
        while (rows.length <= position.row) rows.push([]);
        columns = Math.max(columns, position.column + 1);
      }
      // The grid draws each column in each row, so a sparse sheet (a wide
      // first row, short later rows) can draw more cells than it parsed.
      const shownRows = Math.max(
        1,
        Math.floor(SPREADSHEET_PREVIEW_LIMITS.maxCells / Math.max(1, columns))
      );
      const cut = rows.length > shownRows;
      return {
        rows: cut ? rows.slice(0, shownRows) : rows,
        columns,
        truncated: partial || cut,
        malformed: false,
      };
    } catch {
      return { rows: [], columns: 0, truncated: false, malformed: true };
    }
  }, [sheet]);
  const [header, ...body] = parsed.rows;
  const columns = Array.from({ length: parsed.columns }, (_, index) => index);
  const value = displayValue(parsed.rows[cell.row]?.[cell.column] ?? "");
  const address = `${columnLetter(cell.column)}${cell.row + 1}`;
  // The bar shows a formula cell's formula, as a spreadsheet app does.
  const formula = sheet?.formulas?.[address];

  function selectSheet(index: number) {
    setSelected(index);
    setCell({ row: 0, column: 0 });
  }

  function onKeyDown(event: KeyboardEvent<HTMLDivElement>) {
    const back = event.shiftKey ? -1 : 1;
    const move = new Map<string, [number, number]>([
      ["ArrowUp", [-1, 0]],
      ["ArrowDown", [1, 0]],
      ["ArrowLeft", [0, -forward]],
      ["ArrowRight", [0, forward]],
      ["Enter", [back, 0]],
      ["Tab", [0, back]],
    ]).get(event.key);
    if (!move || parsed.rows.length === 0) return;
    const row = Math.min(
      parsed.rows.length - 1,
      Math.max(0, cell.row + move[0])
    );
    const column = Math.min(
      parsed.columns - 1,
      Math.max(0, cell.column + move[1])
    );
    // Tab at the last cell leaves the grid, as from any other control.
    if (event.key === "Tab" && row === cell.row && column === cell.column)
      return;
    event.preventDefault();
    setCell({ row, column });
    revealCell(event.currentTarget, row, column);
  }

  function onMouseDown(event: MouseEvent<HTMLDivElement>) {
    if (!(event.target instanceof Element)) return;
    const [row, column] = (
      event.target.closest("[data-cell]")?.getAttribute("data-cell") ?? ""
    )
      .split(":")
      .map(Number);
    if (row === undefined || column === undefined || Number.isNaN(column))
      return;
    setCell({ row, column });
  }

  function onCopy(event: ClipboardEvent<HTMLDivElement>) {
    if (window.getSelection()?.toString()) return;
    event.preventDefault();
    event.clipboardData.setData("text/plain", value);
  }

  function renderCell(text: string | undefined, row: number, column: number) {
    const shown = displayValue(text ?? "");
    const active = cell.row === row && cell.column === column;
    return (
      <td
        key={column}
        data-cell={`${row}:${column}`}
        aria-label={shown}
        className={cn(
          CELL_CLASS,
          alignsEnd(shown) ? "text-end" : "text-start",
          active &&
            "relative outline-2 -outline-offset-1 outline-action-selection-05"
        )}
      >
        <div className={CELL_TEXT_CLASS}>
          <Text
            font={row === 0 ? "secondary-action" : "secondary-body"}
            color="text-04"
            maxLines={1}
          >
            {shown}
          </Text>
        </div>
      </td>
    );
  }

  return (
    <Section
      gap={0}
      padding={page ? 0 : 4}
      alignItems="stretch"
      justifyContent="start"
    >
      {/* The bottom margin keeps the sheet tabs clear of the floating actions */}
      <Section
        gap={0}
        alignItems="stretch"
        justifyContent="start"
        className={cn(
          "overflow-hidden rounded-08 border border-border-01 bg-background-neutral-00",
          page ? "shadow-02" : "mb-12"
        )}
      >
        {header && (
          <Section
            height="auto"
            flexDirection="row"
            justifyContent="start"
            alignItems="stretch"
            gap={0}
            className="shrink-0 border-b border-border-01"
            aria-live="polite"
            aria-atomic
          >
            <div
              aria-label={t("spreadsheet.cellAddress")}
              className="w-20 shrink-0 border-e border-border-01 px-2 py-1"
            >
              <Text as="p" font="secondary-mono" color="text-04">
                {address}
              </Text>
            </div>
            <div
              aria-label={t("spreadsheet.cellValue")}
              className="min-w-0 flex-1 px-2 py-1"
            >
              <Text
                as="p"
                font="secondary-body"
                color="text-04"
                maxLines={1}
                overflowTooltip
              >
                {formula ?? value}
              </Text>
            </div>
          </Section>
        )}
        <div
          // A new sheet starts at its first cell, not at the old scroll.
          key={selected}
          // The grid takes focus so the arrow keys move the selected cell.
          role="grid"
          aria-label={stripBidiControls(sheet?.name ?? "")}
          aria-rowcount={parsed.rows.length}
          aria-colcount={parsed.columns}
          tabIndex={0}
          onKeyDown={onKeyDown}
          onMouseDown={onMouseDown}
          onCopy={onCopy}
          className="min-h-0 flex-1 overflow-auto outline-none"
        >
          {(parsed.malformed || parsed.truncated) && (
            <div role="status" className="px-3 py-2">
              <Text as="p" font="secondary-body" color="text-03">
                {parsed.malformed
                  ? t("spreadsheet.malformed")
                  : t("spreadsheet.truncated", {
                      rows: SPREADSHEET_PREVIEW_LIMITS.maxRows,
                      columns: SPREADSHEET_PREVIEW_LIMITS.maxColumns,
                      cells: SPREADSHEET_PREVIEW_LIMITS.maxCells,
                    })}
              </Text>
            </div>
          )}
          {header ? (
            <table className="min-w-full border-separate border-spacing-0">
              <thead className="sticky top-0 z-20">
                <tr aria-hidden>
                  <td
                    aria-hidden
                    data-corner
                    className={cn(ROW_HEADING_CLASS, "z-30 h-6")}
                  />
                  {columns.map((column) => (
                    <th
                      key={column}
                      className={cn(
                        HEADING_CLASS,
                        "h-6",
                        column === cell.column && SELECTED_HEADING_CLASS
                      )}
                    >
                      <Text
                        font="secondary-body"
                        color={column === cell.column ? "text-05" : "text-03"}
                      >
                        {columnLetter(column)}
                      </Text>
                    </th>
                  ))}
                  <td
                    aria-hidden
                    className={cn(HEADING_CLASS, "w-full border-e-0")}
                  />
                </tr>
                {/* The first row stays in view: it is usually the headings */}
                <tr className="bg-background-neutral-00">
                  <th
                    aria-hidden
                    className={cn(
                      ROW_HEADING_CLASS,
                      "border-b-border-03",
                      cell.row === 0 && SELECTED_HEADING_CLASS
                    )}
                  >
                    <Text
                      font="secondary-body"
                      color={cell.row === 0 ? "text-05" : "text-03"}
                    >
                      1
                    </Text>
                  </th>
                  {columns.map((column) => (
                    <th
                      key={column}
                      scope="col"
                      data-cell={`0:${column}`}
                      aria-label={displayValue(header[column] ?? "")}
                      className={cn(
                        CELL_CLASS,
                        "border-b-border-03 bg-background-neutral-00 font-normal",
                        alignsEnd(header[column] ?? "")
                          ? "text-end"
                          : "text-start",
                        cell.row === 0 &&
                          cell.column === column &&
                          "outline-2 -outline-offset-1 outline-action-selection-05"
                      )}
                    >
                      <div className={CELL_TEXT_CLASS}>
                        <Text
                          font="secondary-action"
                          color="text-04"
                          maxLines={1}
                        >
                          {displayValue(header[column] ?? "")}
                        </Text>
                      </div>
                    </th>
                  ))}
                  <td
                    aria-hidden
                    className={
                      "w-full border-b border-border-03 bg-background-neutral-00"
                    }
                  />
                </tr>
              </thead>
              <tbody>
                {body.map((row, index) => {
                  const rowIndex = index + 1;
                  return (
                    <tr key={rowIndex}>
                      <th
                        aria-hidden
                        className={cn(
                          ROW_HEADING_CLASS,
                          rowIndex === cell.row && SELECTED_HEADING_CLASS
                        )}
                      >
                        <Text
                          font="secondary-body"
                          color={rowIndex === cell.row ? "text-05" : "text-03"}
                        >
                          {String(rowIndex + 1)}
                        </Text>
                      </th>
                      {columns.map((column) =>
                        renderCell(row[column], rowIndex, column)
                      )}
                      <td
                        aria-hidden
                        className="w-full border-b border-border-01"
                      />
                    </tr>
                  );
                })}
                {Array.from(
                  {
                    length: Math.max(0, MIN_SHOWN_ROWS - parsed.rows.length),
                  },
                  (_, index) => parsed.rows.length + index
                ).map((rowIndex) => (
                  <tr key={rowIndex} aria-hidden>
                    <td className={ROW_HEADING_CLASS}>
                      <Text font="secondary-body" color="text-03">
                        {String(rowIndex + 1)}
                      </Text>
                    </td>
                    {columns.map((column) => (
                      <td
                        key={column}
                        aria-hidden
                        className="h-6 border-b border-e border-border-01"
                      />
                    ))}
                    <td
                      aria-hidden
                      className="w-full border-b border-border-01"
                    />
                  </tr>
                ))}
              </tbody>
            </table>
          ) : (
            !parsed.malformed && (
              <div className="p-3">
                <Text as="p" font="secondary-body" color="text-03">
                  {t("spreadsheet.empty")}
                </Text>
              </div>
            )
          )}
        </div>
        {sheets.length > 1 && (
          <div className="shrink-0 border-t border-border-01 bg-background-neutral-01 px-2">
            <Tabs
              variant="underline"
              value={String(selected)}
              onValueChange={(next) => selectSheet(Number(next))}
            >
              <Tabs.List enableScrollArrows>
                {sheets.map(({ name }, index) => (
                  <Tabs.Trigger key={index} value={String(index)}>
                    {stripBidiControls(name)}
                  </Tabs.Trigger>
                ))}
              </Tabs.List>
            </Tabs>
          </div>
        )}
        {header && (
          <Section
            height="auto"
            padding={[1, 2]}
            flexDirection="row"
            justifyContent="end"
            className="shrink-0 border-t border-border-01 bg-background-neutral-01"
          >
            <Text as="p" font="secondary-body" color="text-03">
              {t("spreadsheet.counts", {
                rows: parsed.rows.length,
                columns: parsed.columns,
              })}
            </Text>
          </Section>
        )}
      </Section>
    </Section>
  );
}
