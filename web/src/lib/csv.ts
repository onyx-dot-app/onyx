import type { SpreadsheetSheet, SpreadsheetPreviewData } from "@/lib/types";

export const SPREADSHEET_PREVIEW_LIMITS = {
  maxRows: 1000,
  maxColumns: 100,
  maxCharacters: 2_000_000,
  maxCells: 5000,
};

export interface CsvParseResult {
  rows: string[][];
  truncated: boolean;
}

interface CsvLimits {
  maxRows?: number;
  maxColumns?: number;
  maxCharacters?: number;
  maxCells?: number;
  /** The content is only the start of a file: a last record with no end is
   * left out, unless it is the only one. */
  cut?: boolean;
}

/** Parses RFC 4180 cells, including quoted newlines, with bounded work. */
export function parseCsv(
  content: string,
  {
    maxRows = Infinity,
    maxColumns = Infinity,
    maxCharacters = Infinity,
    maxCells = Infinity,
    cut = false,
  }: CsvLimits = {}
): CsvParseResult {
  const rows: string[][] = [];
  let row: string[] = [];
  let cell: string = "";
  let cells: number = 0;
  let quoted: boolean = false;
  let closedQuote: boolean = false;
  let truncated: boolean = content.length > maxCharacters;
  const source = content.slice(0, maxCharacters).replace(/^\uFEFF/, "");
  for (let index = 0; index < source.length; index++) {
    const char = source[index];
    if (closedQuote && char !== "," && char !== "\n" && char !== "\r")
      throw new Error("Malformed CSV: text after a quoted field");
    if (char === '"') {
      if (quoted && source[index + 1] === '"') {
        cell += '"';
        index++;
      } else if (quoted) {
        quoted = false;
        closedQuote = true;
      } else if (cell === "") quoted = true;
      else throw new Error("Malformed CSV: quote in an unquoted field");
    } else if (!quoted && (char === "," || char === "\n" || char === "\r")) {
      if (row.length < maxColumns && cells < maxCells) {
        row.push(cell);
        cells++;
      } else truncated = true;
      cell = "";
      closedQuote = false;
      if (char !== ",") {
        if (char === "\r" && source[index + 1] === "\n") index++;
        rows.push(row);
        row = [];
        if (rows.length >= maxRows || cells >= maxCells)
          return { rows, truncated: index < source.length - 1 || truncated };
      }
    } else cell += char;
  }
  if (quoted && !cut && content.length <= maxCharacters)
    throw new Error("Malformed CSV: unterminated quoted field");
  if (cell || row.length || (source.length > 0 && !/[\r\n]$/.test(source))) {
    if (cut && rows.length > 0) return { rows, truncated: true };
    if (row.length < maxColumns && cells < maxCells) {
      row.push(cell);
      cells++;
    } else truncated = true;
    rows.push(row);
  }
  return { rows, truncated };
}

function isFormulaMap(value: unknown): value is Record<string, string> {
  return (
    typeof value === "object" &&
    value !== null &&
    !Array.isArray(value) &&
    Object.values(value).every((formula) => typeof formula === "string")
  );
}

export function parseSpreadsheetPreview(
  jsonText: string
): SpreadsheetPreviewData | null {
  try {
    const parsed: unknown = JSON.parse(jsonText);
    if (
      typeof parsed !== "object" ||
      parsed === null ||
      !("sheets" in parsed) ||
      !Array.isArray(parsed.sheets)
    ) {
      return null;
    }
    const sheets: unknown[] = parsed.sheets;
    const validated: SpreadsheetSheet[] = [];
    for (const sheet of sheets) {
      if (
        typeof sheet !== "object" ||
        sheet === null ||
        !("name" in sheet) ||
        typeof sheet.name !== "string" ||
        !("csv" in sheet) ||
        typeof sheet.csv !== "string" ||
        !("truncated" in sheet) ||
        typeof sheet.truncated !== "boolean"
      )
        return null;
      const formulas = "formulas" in sheet ? sheet.formulas : undefined;
      if (formulas !== undefined && !isFormulaMap(formulas)) return null;
      const valid: SpreadsheetSheet = {
        name: sheet.name,
        csv: sheet.csv,
        truncated: sheet.truncated,
      };
      if (formulas !== undefined) valid.formulas = formulas;
      validated.push(valid);
    }
    return { sheets: validated };
  } catch {
    return null;
  }
}

/** Separates malformed CSV from a valid empty spreadsheet. */
export function parseSpreadsheetCsv(content: string) {
  try {
    // Preserve cell whitespace and remove only one final record separator.
    return { rows: parseCsv(content.replace(/\r?\n$/, "")).rows, error: false };
  } catch {
    return { rows: [], error: true };
  }
}
