// SpreadsheetContent — renders tabular chat files via `?parsed=true`.
// Spreadsheets (xlsx) come back as a backend-parsed JSON payload of per-sheet
// CSV text (instead of raw binary bytes); anything else (e.g. a real CSV) is
// passed through raw by the backend and rendered as a single CSV sheet, so
// routing here never depends solely on the file's display name.
import { IconLoader } from "@opal/loaders";
import React, { useState, useEffect } from "react";
import { useTranslations } from "next-intl";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { ContentComponentProps } from "./ExpandableContentWrapper";
import { parseSpreadsheetPreview, parseSpreadsheetCsv } from "@/lib/csv";
import type { SpreadsheetSheet } from "@/lib/types";
import { SvgAlertCircle } from "@opal/icons";
import { Button, Text } from "@opal/components";
import { cn } from "@opal/utils";
import { fetchChatFile } from "@/lib/chat/svc";

// Matches the guard CsvContent applies when rendering raw CSV bodies.
const MAX_RAW_CSV_SIZE_MB = 5;

// HTML table cells are limited to a colSpan of 1000, even for wider CSVs.
const MAX_COL_SPAN = 1000;

function paddingSpans(width: number): number[] {
  return Array.from({ length: Math.ceil(width / MAX_COL_SPAN) }, (_, index) =>
    Math.min(MAX_COL_SPAN, width - index * MAX_COL_SPAN)
  );
}

interface SheetTableProps {
  sheet: SpreadsheetSheet;
}

function SheetTable({ sheet }: SheetTableProps) {
  const t = useTranslations("common.spreadsheet");
  const { rows, error: parseError } = parseSpreadsheetCsv(sheet.csv);
  const headers = rows[0];
  const columnCount = rows.reduce(
    (width, row) => Math.max(width, row.length),
    0
  );
  const columns = Array.from({ length: columnCount }, (_, index) => index);

  if (parseError) {
    return (
      <div role="alert" className="py-8">
        <Text as="p" font="main-ui-body" color="text-03">
          {t("error.title")}
        </Text>
      </div>
    );
  }

  if (!headers || headers.length === 0) {
    return (
      <div className="flex flex-col items-center justify-center gap-2 py-8">
        <Text as="p" font="main-ui-body" color="text-03">
          {sheet.truncated ? t("sheet.tooLarge") : t("sheet.empty")}
        </Text>
      </div>
    );
  }

  return (
    <Table>
      <TableHeader className="sticky top-0 z-sticky">
        <TableRow className="bg-background-tint-01">
          {columns.map((index) => (
            <TableHead key={index}>
              <Text as="p" maxLines={2} font="main-ui-action" color="text-03">
                {headers[index] ?? ""}
              </Text>
            </TableHead>
          ))}
        </TableRow>
      </TableHeader>

      <TableBody>
        {rows.slice(1).map((row, rowIndex) => (
          <TableRow key={rowIndex}>
            {row.map((cell, cellIndex) => (
              <TableCell
                className={cn(
                  cellIndex === 0 && "sticky start-0 bg-background-tint-01",
                  "py-0 px-4"
                )}
                key={cellIndex}
              >
                {cell}
              </TableCell>
            ))}
            {paddingSpans(columnCount - row.length).map((span, index) => (
              <TableCell
                key={`padding-${index}`}
                aria-hidden
                colSpan={span}
                className="py-0 px-4"
              />
            ))}
          </TableRow>
        ))}
        {sheet.truncated && (
          <TableRow>
            <TableCell
              colSpan={Math.min(columnCount, MAX_COL_SPAN)}
              className="py-2 px-4"
            >
              <Text as="p" font="secondary-body" color="text-04">
                {t("preview.truncated")}
              </Text>
            </TableCell>
            {paddingSpans(Math.max(0, columnCount - MAX_COL_SPAN)).map(
              (span, index) => (
                <TableCell
                  key={`padding-${index}`}
                  aria-hidden
                  colSpan={span}
                  className="py-0 px-4"
                />
              )
            )}
          </TableRow>
        )}
      </TableBody>
    </Table>
  );
}

interface SpreadsheetSheetsViewProps {
  sheets: SpreadsheetSheet[];
  className?: string;
}

function SpreadsheetSheetsView({
  sheets,
  className,
}: SpreadsheetSheetsViewProps) {
  const t = useTranslations("common.spreadsheet");
  const [activeSheetIndex, setActiveSheetIndex] = useState(0);
  const activeSheet = sheets[activeSheetIndex] ?? sheets[0];

  if (!activeSheet) {
    return (
      <div className="flex flex-col items-center justify-center gap-2 py-8">
        <SvgAlertCircle className="w-8 h-8 stroke-error" />
        <Text as="p" font="main-ui-body" color="text-03">
          {t("preview.unavailable")}
        </Text>
      </div>
    );
  }

  return (
    <div className={cn("flex flex-col w-full", className)}>
      {sheets.length > 1 && (
        <div className="flex flex-row gap-1 p-2 overflow-x-auto shrink-0">
          {sheets.map((sheet, index) => (
            <Button
              key={index}
              size="sm"
              prominence={index === activeSheetIndex ? "secondary" : "tertiary"}
              onClick={() => setActiveSheetIndex(index)}
            >
              {sheet.name}
            </Button>
          ))}
        </div>
      )}
      <div className="flex relative min-h-0 overflow-auto">
        <SheetTable sheet={activeSheet} />
      </div>
    </div>
  );
}

function SpreadsheetContent({
  fileDescriptor,
  expanded = false,
}: ContentComponentProps) {
  const t = useTranslations("common.spreadsheet");
  const [sheets, setSheets] = useState<SpreadsheetSheet[] | null>(null);
  const [isFetching, setIsFetching] = useState(true);

  // Cache parsed sheets across mounts so closing other modals doesn't force a
  // refetch. Keyed by file id; safe because chat file ids are unique.
  const cacheKey = fileDescriptor.id;

  useEffect(() => {
    const cached = spreadsheetCache.get(cacheKey);
    if (cached) {
      setSheets(cached);
      setIsFetching(false);
      return;
    }

    let cancelled = false;
    const fetchSheets = async () => {
      setIsFetching(true);
      try {
        const response = await fetchChatFile(cacheKey, "parsed");
        const contentType = response.headers.get("Content-Type") ?? "";

        let fetchedSheets: SpreadsheetSheet[];
        if (contentType.toLowerCase().includes("application/json")) {
          const preview = parseSpreadsheetPreview(await response.text());
          if (!preview) {
            throw new Error("Failed to parse spreadsheet preview");
          }
          fetchedSheets = preview.sheets;
        } else {
          const contentLength = response.headers.get("Content-Length");
          const fileSizeInMB = contentLength
            ? parseInt(contentLength) / (1024 * 1024)
            : 0;
          if (fileSizeInMB > MAX_RAW_CSV_SIZE_MB) {
            throw new Error(
              `File size exceeds the maximum limit of ${MAX_RAW_CSV_SIZE_MB}MB`
            );
          }
          fetchedSheets = [
            {
              name: t("sheet.defaultName"),
              csv: await response.text(),
              truncated: false,
            },
          ];
        }

        if (!cancelled) {
          setSheets(fetchedSheets);
          spreadsheetCache.set(cacheKey, fetchedSheets);
        }
      } catch (error) {
        console.error("Error fetching spreadsheet preview:", error);
        if (!cancelled) {
          setSheets(null);
        }
      } finally {
        if (!cancelled) {
          setIsFetching(false);
        }
      }
    };
    fetchSheets();
    return () => {
      cancelled = true;
    };
  }, [cacheKey, t]);

  if (isFetching) {
    return (
      <div className="flex items-center justify-center h-[300px]">
        <IconLoader />
      </div>
    );
  }

  if (!sheets || sheets.length === 0) {
    return (
      <div className="flex flex-col items-center justify-center gap-2 py-8">
        <SvgAlertCircle className="w-8 h-8 stroke-error" />
        <Text as="p" font="main-ui-body" color="text-03">
          {t("error.title")}
        </Text>
        <Text as="p" font="main-ui-body" color="text-04">
          {t("error.description")}
        </Text>
      </div>
    );
  }

  return (
    <SpreadsheetSheetsView
      sheets={sheets}
      className={expanded ? "max-h-[600px]" : "max-h-[300px]"}
    />
  );
}

export default SpreadsheetContent;

const spreadsheetCache = new Map<string, SpreadsheetSheet[]>();

export { parseSpreadsheetPreview } from "@/lib/csv";
export type { SpreadsheetSheet, SpreadsheetPreviewData } from "@/lib/types";
