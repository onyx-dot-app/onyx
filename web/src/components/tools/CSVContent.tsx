import { parseCsv } from "@/lib/csv";
// CsvContent
import { IconLoader } from "@opal/loaders";
import React from "react";
import useSWR from "swr";
import { SWR_KEYS } from "@/lib/swr-keys";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { ContentComponentProps } from "./ExpandableContentWrapper";
import { SvgAlertCircle } from "@opal/icons";
import { Text } from "@opal/components";
import { cn } from "@opal/utils";

const CsvContent: React.FC<ContentComponentProps> = ({
  fileDescriptor,
  expanded = false,
}) => {
  // Parsed CSVs stay in a module cache across mounts, so a preview whose SWR
  // cache is scoped (and dropped on close) does not refetch the file.
  const fileId = fileDescriptor.id;
  const { data: parsed, isLoading: isFetching } = useSWR(
    SWR_KEYS.chatFileCsv(fileId),
    () => loadCsv(fileId),
    {
      fallbackData: csvCache.get(fileId),
      revalidateOnFocus: false,
      revalidateOnReconnect: false,
      revalidateIfStale: false,
      shouldRetryOnError: false,
      onError: (error: Error) =>
        console.error("Error fetching CSV file:", error),
    }
  );
  const headers = parsed?.headers ?? [];
  const data = parsed?.data ?? [];

  if (isFetching) {
    return (
      <div className="flex items-center justify-center h-[300px]">
        <IconLoader />
      </div>
    );
  }

  return (
    <div
      className={cn(
        "flex relative overflow-auto",
        expanded ? "max-h-[600px]" : "max-h-[300px]"
      )}
    >
      <Table>
        <TableHeader className="sticky top-0 z-sticky">
          <TableRow className="bg-background-tint-01">
            {headers.map((header, index) => (
              <TableHead key={index}>
                <Text as="p" color="text-03" maxLines={2}>
                  {header}
                </Text>
              </TableHead>
            ))}
          </TableRow>
        </TableHeader>

        <TableBody>
          {data.length > 0 ? (
            data.map((row, rowIndex) => (
              <TableRow key={rowIndex}>
                {headers.map((header, cellIndex) => (
                  <TableCell
                    className={cn(
                      cellIndex === 0 && "sticky start-0 bg-background-tint-01",
                      "py-0 px-4"
                    )}
                    key={cellIndex}
                  >
                    {row[header]}
                  </TableCell>
                ))}
              </TableRow>
            ))
          ) : (
            <TableRow>
              <TableCell colSpan={headers.length} className="text-center py-8">
                <div className="flex flex-col items-center justify-center space-y-2">
                  <SvgAlertCircle className="w-8 h-8 stroke-error" />
                  <Text as="p" color="text-03">
                    {headers.length === 0
                      ? "Error loading CSV"
                      : "No data available"}
                  </Text>
                  <Text as="p" color="text-04">
                    {headers.length === 0
                      ? "The CSV file may be too large or couldn't be loaded properly."
                      : ""}
                  </Text>
                </div>
              </TableCell>
            </TableRow>
          )}
        </TableBody>
      </Table>
    </div>
  );
};

export default CsvContent;

interface ParsedCsv {
  headers: string[];
  data: Record<string, string>[];
}

const csvCache = new Map<string, ParsedCsv>();

async function loadCsv(id: string): Promise<ParsedCsv> {
  const cached = csvCache.get(id);
  if (cached) return cached;

  const response = await fetch(`/api/chat/file/${id}`);
  if (!response.ok) {
    throw new Error("Failed to fetch CSV file");
  }

  const contentLength = response.headers.get("Content-Length");
  const fileSizeInMB = contentLength
    ? parseInt(contentLength) / (1024 * 1024)
    : 0;
  const MAX_FILE_SIZE_MB = 5;

  if (fileSizeInMB > MAX_FILE_SIZE_MB) {
    throw new Error("File size exceeds the maximum limit of 5MB");
  }

  const csvData = await response.text();
  const rows = parseCsv(csvData.trim()).rows;
  const firstRow = rows[0];
  if (!firstRow) {
    throw new Error("CSV file is empty");
  }
  const parsedHeaders = firstRow;

  const parsedData: Record<string, string>[] = rows.slice(1).map((fields) => {
    return parsedHeaders.reduce<Record<string, string>>(
      (obj, header, index) => {
        const val = fields[index];
        if (val !== undefined) {
          obj[header] = val;
        }
        return obj;
      },
      {}
    );
  });
  const parsed = { headers: parsedHeaders, data: parsedData };
  csvCache.set(id, parsed);
  return parsed;
}
