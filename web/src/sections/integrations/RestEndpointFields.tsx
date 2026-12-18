"use client";

import { useEffect, useRef, useState, type ReactNode } from "react";
import { useTranslations } from "next-intl";
import {
  Badge,
  Button,
  Collapsible,
  InputSingleSelect,
  InputSingleUpload,
  InputTextArea,
  InputTypeIn,
  Text,
} from "@opal/components";
import { SvgCode, SvgListTree, SvgPlus, SvgTrash, SvgX } from "@opal/icons";
import { InputErrorText, InputVertical, Section, toast } from "@opal/layouts";
import { importOpenApiSpec } from "@/lib/integrations/svc";
import type {
  EndpointLineError,
  OpenApiConfigView,
} from "@/lib/integrations/types";
import {
  SPEC_MAX_SIZE_KB,
  restBaseUrl,
  serverVariable,
  specTextTooLarge,
  specBaseUrl,
} from "@/sections/integrations/detectApi";
import { fetchErrorDetail } from "@/lib/fetcher";

/** The REST endpoint form: a base URL and one endpoint per line. */
export interface RestDraft {
  /** The imported or stored document that the lines edit; null for none. */
  document: string | null;
  baseUrl: string;
  endpoints: string;
}

export function restDraftFrom(view: OpenApiConfigView): RestDraft {
  return {
    document: view.openapi_document,
    baseUrl: view.base_url,
    endpoints: view.endpoints.join("\n"),
  };
}

interface RestEndpointFieldsProps {
  draft: RestDraft;
  onChange: (draft: RestDraft) => void;
  lineErrors: EndpointLineError[];
  showErrors: boolean;
  /** False for a stored app with no endpoints, which may stay with none. */
  endpointsRequired: boolean;
  /** Also true while an import runs; the parent holds that state. */
  disabled: boolean;
  onImportingChange: (importing: boolean) => void;
  /** A refused or failed import; the parent blocks Save while it is set. */
  importError: string | null;
  onImportErrorChange: (importError: string | null) => void;
  /** Shown under the Base URL, such as a URL that Onyx guessed. */
  baseUrlWarning?: string;
  /** Replaces the endpoint lines, such as the operation picker of a large
   * spec. */
  endpoints?: ReactNode;
  /** The operations that a detected spec could not turn into endpoints. */
  initialSkipped?: string[];
  /** Where the spec came from, such as its URL or file name, when the URL
   * check already imported it: it shows read-only, and Replace shows the
   * import. */
  spec?: string;
}

export default function RestEndpointFields({
  draft,
  onChange: changeDraft,
  lineErrors,
  showErrors,
  endpointsRequired,
  disabled,
  onImportingChange: reportBusy,
  importError,
  onImportErrorChange: reportImportError,
  baseUrlWarning,
  endpoints,
  initialSkipped = [],
  spec,
}: RestEndpointFieldsProps) {
  const t = useTranslations("admin.integrations.add.rest");
  const tAdd = useTranslations("admin.integrations.add");
  const [specUrl, setSpecUrl] = useState("");
  const [replacing, setReplacing] = useState(false);
  // Save drops the actions of these operations, so show them before Save.
  const [skipped, setSkipped] = useState(initialSkipped);
  const [rejected, setRejected] = useState(false);
  // The control whose failure `importError` shows; each control clears only its own.
  const [errorSource, setErrorSource] = useState<"file" | "url" | null>(null);
  // True from a file pick until its text arrives, so an empty or unreadable
  // file is told apart from the clear button, which also reports "".
  const readingFileRef = useRef(false);
  // A Cancel mounts the fields again. The old fields then stop reporting to
  // the page, and end the busy state that they reported.
  const mounted = useRef(true);
  const busy = useRef(false);
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- marks unmount so async file and spec reads stop reporting to the page, and ends the busy state they reported
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
      if (busy.current) reportBusy(false);
    };
  }, []);
  const onChange = (next: RestDraft) => {
    if (mounted.current) changeDraft(next);
  };
  const onImportingChange = (next: boolean) => {
    busy.current = next;
    if (mounted.current) reportBusy(next);
  };
  const onImportErrorChange = (next: string | null) => {
    if (mounted.current) reportImportError(next);
  };
  const variable = serverVariable(draft.baseUrl);
  const variableHint =
    variable !== null ? t("baseUrl.variable", { variable }) : undefined;

  async function runImport(
    body: { openapi_document: string } | { spec_url: string }
  ) {
    onImportingChange(true);
    try {
      const view = await importOpenApiSpec(body);
      if (!mounted.current) return;
      setSkipped(view.skipped);
      // Saving a spec with no endpoints would drop every current action.
      if (view.endpoints.length === 0) {
        setErrorSource("spec_url" in body ? "url" : "file");
        onImportErrorChange(t("import.noActions"));
        return;
      }
      // Onyx can find the spec under the URL or after a redirect.
      const specUrl =
        "spec_url" in body ? (view.spec_url ?? body.spec_url) : null;
      // A file gives no URL to resolve a relative server against, and a spec
      // with no single server gives no URL, so the Base URL stays.
      onChange({
        ...restDraftFrom(view),
        baseUrl:
          specBaseUrl(view.base_url, view.base_url.trim() ? specUrl : null) ??
          (draft.baseUrl.trim() || view.base_url),
      });
      setErrorSource(null);
      onImportErrorChange(null);
      toast.success(t("import.done", { count: view.endpoints.length }));
    } catch (error) {
      setErrorSource("spec_url" in body ? "url" : "file");
      onImportErrorChange(fetchErrorDetail(error) ?? t("import.failed"));
    } finally {
      onImportingChange(false);
    }
  }

  return (
    <>
      {spec !== undefined && !replacing ? (
        <InputVertical mutedTitle title={t("import.chosenTitle")}>
          <Section gap={2} alignItems="stretch" height="auto">
            <Section flexDirection="row" gap={2} height="auto">
              <InputTypeIn
                aria-label={t("import.chosenTitle")}
                value={spec}
                variant="readOnly"
              />
              <Button
                type="button"
                prominence="secondary"
                disabled={disabled}
                onClick={() => setReplacing(true)}
              >
                {t("import.replace")}
              </Button>
            </Section>
            <SkippedOperations lines={skipped} />
          </Section>
        </InputVertical>
      ) : (
        <InputVertical
          mutedTitle
          title={t("import.title")}
          description={t("import.description")}
          suffix="optional"
          error={importError ?? undefined}
        >
          <Section gap={2} alignItems="stretch" height="auto">
            <Section flexDirection="row" gap={1} height="auto">
              <InputSingleUpload
                accept=".json,.yaml,.yml,application/json,application/yaml,text/yaml"
                placeholder={t("import.upload")}
                variant={disabled ? "disabled" : "primary"}
                maxSizeKb={SPEC_MAX_SIZE_KB}
                onFileSizeExceeded={() => {
                  setRejected(true);
                  setErrorSource("file");
                  onImportErrorChange(tAdd("api.tooLarge"));
                }}
                // Called before setValue, which may start an import.
                onReadingChange={(reading) => {
                  if (reading) readingFileRef.current = true;
                  onImportingChange(reading);
                }}
                setValue={(text) => {
                  if (!mounted.current) return;
                  const fromFile = readingFileRef.current;
                  readingFileRef.current = false;
                  // A blank or unreadable file is a failed import; a clear
                  // keeps the current spec.
                  const failed = !text.trim() && (fromFile || text !== "");
                  setRejected(failed);
                  const over = specTextTooLarge(text);
                  if (over || failed) {
                    setErrorSource("file");
                    onImportErrorChange(
                      over ? tAdd("api.tooLarge") : t("import.failed")
                    );
                  } else if (errorSource === "file") {
                    setErrorSource(null);
                    onImportErrorChange(null);
                  }
                  if (!over && text.trim())
                    void runImport({ openapi_document: text });
                }}
              />
              {rejected && errorSource === "file" && importError !== null && (
                <Button
                  type="button"
                  size="sm"
                  prominence="tertiary"
                  icon={SvgX}
                  aria-label={tAdd("api.upload.remove")}
                  onClick={() => {
                    setRejected(false);
                    setErrorSource(null);
                    onImportErrorChange(null);
                  }}
                />
              )}
            </Section>
            <Section flexDirection="row" gap={2} height="auto">
              <InputTypeIn
                aria-label={t("import.url")}
                placeholder={t("import.urlPlaceholder")}
                value={specUrl}
                variant={disabled ? "disabled" : "primary"}
                onChange={(event) => {
                  setSpecUrl(event.target.value);
                  if (!event.target.value.trim() && errorSource === "url") {
                    setErrorSource(null);
                    onImportErrorChange(null);
                  }
                }}
              />
              <Button
                type="button"
                prominence="secondary"
                disabled={disabled || !specUrl.trim()}
                onClick={() => void runImport({ spec_url: specUrl.trim() })}
              >
                {t("import.submit")}
              </Button>
            </Section>
            <SkippedOperations lines={skipped} />
          </Section>
        </InputVertical>
      )}
      <InputVertical
        mutedTitle
        title={t("baseUrl.title")}
        error={
          showErrors && !restBaseUrl(draft.baseUrl)
            ? (variableHint ?? t("baseUrl.required"))
            : undefined
        }
        warning={variableHint ?? baseUrlWarning}
      >
        <InputTypeIn
          aria-label={t("baseUrl.title")}
          placeholder={t("baseUrl.placeholder")}
          value={draft.baseUrl}
          variant={disabled ? "disabled" : "primary"}
          onChange={(event) =>
            onChange({ ...draft, baseUrl: event.target.value })
          }
        />
      </InputVertical>
      {endpoints ?? (
        <EndpointLinesField
          value={draft.endpoints}
          onChange={(lines) => onChange({ ...draft, endpoints: lines })}
          lineErrors={lineErrors}
          showErrors={showErrors && endpointsRequired}
          disabled={disabled}
        />
      )}
    </>
  );
}

export const HTTP_METHODS = ["GET", "POST", "PUT", "PATCH", "DELETE"] as const;
export type HttpMethod = (typeof HTTP_METHODS)[number];

export interface EndpointRow {
  /** Null when the line does not start with a method that the server takes. */
  method: HttpMethod | null;
  path: string;
  name: string;
  /** The line as read. The row serializes to it until the user changes the
   * row, because the server matches a line of a stored endpoint by its exact
   * text. */
  raw?: string;
}

interface KeyedEndpointRow extends EndpointRow {
  id: number;
}

let nextRowId = 1;
function makeKeyedRow(row: EndpointRow): KeyedEndpointRow {
  return { ...row, id: nextRowId++ };
}

// Match Python str.split() whitespace, which treats U+FEFF as non-whitespace.
const EDGE_WS = /^[^\S\uFEFF]+|[^\S\uFEFF]+$/g;
const INNER_WS = /[^\S\uFEFF]+/g;

export function parseEndpointLine(line: string): EndpointRow {
  const trimmed = line.replace(EDGE_WS, "");
  if (!trimmed) {
    return { method: "GET", path: "", name: "" };
  }
  const [first = "", second = "", third = ""] = splitWords(trimmed, 3);
  const upper = first.toUpperCase();
  const method = HTTP_METHODS.find((m) => m === upper);
  if (method) return { method, path: second, name: third, raw: line };
  // A line that starts with a path has no method. Any other first word is a
  // method that the server does not take.
  if (first.startsWith("/")) {
    const [path = "", name = ""] = splitWords(trimmed, 2);
    return { method: null, path, name, raw: line };
  }
  return { method: null, path: second, name: third, raw: line };
}

/** Splits like Python `str.split(maxsplit=count - 1)`. */
function splitWords(text: string, count: number): string[] {
  const words: string[] = [];
  let rest = text;
  while (words.length < count - 1) {
    const gap = rest.search(/[^\S\uFEFF]/);
    if (gap === -1) break;
    words.push(rest.slice(0, gap));
    rest = rest.slice(gap).replace(EDGE_WS, "");
  }
  words.push(rest);
  return words;
}

export function serializeEndpointRow(row: EndpointRow): string {
  if (row.raw !== undefined) return row.raw;
  const path = row.path.replace(EDGE_WS, "").replace(INNER_WS, "%20");
  const name = row.name.replace(EDGE_WS, "").replace(/[\r\n]+/g, " ");
  if (!path && !name) return "";
  // The line format has no place for a name with no path: the name would be
  // read as the path. The line keeps only the method, and the server asks
  // for the path on that row. With no method also, "?" keeps the line from
  // being empty, because the server skips an empty line.
  const words = path ? [row.method, path, name] : [row.method ?? "?"];
  return words.filter(Boolean).join(" ");
}

export interface ParsedEndpointLine {
  method: string;
  /** The path without its query parameter names. */
  path: string;
  /** Empty when the operation has no summary. */
  summary: string;
}

/** Reads an endpoint line, `METHOD /path?query1&query2 Summary`, as the
 * server writes it. Null for a line in another shape. */
export function readEndpointLine(line: string): ParsedEndpointLine | null {
  const { method, path, name } = parseEndpointLine(line);
  if (method === null || !path.startsWith("/")) return null;
  return {
    method,
    path: path.split("?")[0] ?? path,
    summary: name.trim(),
  };
}

/** The method tag and the path of an endpoint line, on one line. A line in
 * another shape shows as it is. */
export function EndpointMethodPath({ line }: { line: string }) {
  const parsed = readEndpointLine(line);
  if (!parsed) {
    return (
      <Text
        as="p"
        font="secondary-mono"
        color="text-03"
        maxLines={1}
        overflowTooltip
      >
        {line}
      </Text>
    );
  }
  return (
    <Section flexDirection="row" justifyContent="start" gap={2} height="auto">
      {/* A fixed width, so that the paths of a list align. */}
      <Section width={3.5} shrink={false} alignItems="start" height="auto">
        <Badge title={parsed.method} />
      </Section>
      <Text font="secondary-mono" color="text-03" maxLines={1} overflowTooltip>
        {parsed.path}
      </Text>
    </Section>
  );
}

/** The spec operations that an import could not turn into endpoints: one
 * folded section, so a large spec does not fill the page with warnings. */
export function SkippedOperations({ lines }: { lines: string[] }) {
  const t = useTranslations("admin.integrations.add");
  if (lines.length === 0) return null;
  return (
    <Collapsible
      title={t("detected.skippedTitle")}
      font="main-ui-action"
      defaultOpen={false}
      rightChildren={
        <Text font="secondary-body" color="status-warning-05">
          {t("detected.skipped", { count: lines.length })}
        </Text>
      }
    >
      <Section gap={0.5} alignItems="stretch" height="auto">
        {lines.map((line) => {
          // An import line reads "METHOD /path: reason".
          const split = line.indexOf(": ");
          const operation = split < 0 ? line : line.slice(0, split);
          const reason = split < 0 ? "" : line.slice(split + 2);
          return (
            <Section key={line} gap={0.5} alignItems="stretch" height="auto">
              <EndpointMethodPath line={operation} />
              {reason && (
                <Text as="p" font="secondary-body" color="text-03">
                  {reason}
                </Text>
              )}
            </Section>
          );
        })}
      </Section>
    </Collapsible>
  );
}

export function parseEndpointLines(value: string): EndpointRow[] {
  return value.split("\n").map(parseEndpointLine);
}

export function serializeEndpointRows(rows: EndpointRow[]): string {
  return rows.map(serializeEndpointRow).join("\n");
}

interface EndpointLinesFieldProps {
  value: string;
  onChange: (value: string) => void;
  lineErrors: EndpointLineError[];
  showErrors: boolean;
  disabled: boolean;
}

/** Structured endpoint rows (Method, Path, Action Name) with an optional raw
 * text editor, backed by the newline-separated endpoint line format. */
export function EndpointLinesField({
  value,
  onChange,
  lineErrors,
  showErrors,
  disabled,
}: EndpointLinesFieldProps) {
  const t = useTranslations("admin.integrations.add.rest");
  const [textMode, setTextMode] = useState(false);
  const [rows, setRows] = useState<KeyedEndpointRow[]>(() =>
    parseEndpointLines(value).map(makeKeyedRow)
  );
  const [syncedValue, setSyncedValue] = useState(value);

  // Sync local rows when `value` changes externally (e.g. OpenAPI spec import
  // or editing in raw text mode).
  if (value !== syncedValue) {
    setSyncedValue(value);
    // A line that did not change keeps its row. The row can hold a name
    // with no path, which the line cannot hold.
    // The row at the same place comes first: two rows can have the same line.
    const lines = value.split("\n");
    const samePlace = lines.map((line, index) => {
      const row = rows[index];
      return row && serializeEndpointRow(row) === line ? row : undefined;
    });
    const unused = rows.filter((row) => !samePlace.includes(row));
    setRows(
      lines.map((line, index) => {
        const same = samePlace[index];
        if (same) return same;
        const at = unused.findIndex(
          (row) => serializeEndpointRow(row) === line
        );
        const [moved] = at === -1 ? [] : unused.splice(at, 1);
        return moved ?? makeKeyedRow(parseEndpointLine(line));
      })
    );
  }

  function commitRows(next: KeyedEndpointRow[]) {
    const normalized =
      next.length > 0
        ? next
        : [makeKeyedRow({ method: "GET", path: "", name: "" })];
    const serialized = serializeEndpointRows(normalized);
    setRows(normalized);
    setSyncedValue(serialized);
    onChange(serialized);
  }

  function updateRow(index: number, patch: Partial<EndpointRow>) {
    commitRows(
      rows.map((row, i) =>
        i === index ? { ...row, ...patch, raw: undefined } : row
      )
    );
  }

  function addRow() {
    commitRows([...rows, makeKeyedRow({ method: "GET", path: "", name: "" })]);
  }

  function removeRow(index: number) {
    commitRows(rows.filter((_, i) => i !== index));
  }

  const lines = value.split("\n");
  const hasEndpoint = lines.some((line) => line.trim());
  const errorsByLine = new Map<number, EndpointLineError[]>();
  const extraErrors: EndpointLineError[] = [];
  for (const error of lineErrors) {
    if (error.line >= 0 && error.line < rows.length) {
      const list = errorsByLine.get(error.line) ?? [];
      list.push(error);
      errorsByLine.set(error.line, list);
    } else {
      extraErrors.push(error);
    }
  }

  return (
    <InputVertical
      mutedTitle
      title={t("endpoints.title")}
      description={t("endpoints.description")}
      rightChildren={
        <Button
          type="button"
          size="sm"
          prominence="tertiary"
          icon={textMode ? SvgListTree : SvgCode}
          disabled={disabled}
          onClick={() => setTextMode((prev) => !prev)}
        >
          {textMode ? t("endpoints.structuredView") : t("endpoints.editAsText")}
        </Button>
      }
      error={showErrors && !hasEndpoint ? t("endpoints.required") : undefined}
    >
      {textMode ? (
        <Section gap={1} alignItems="stretch" height="auto">
          <InputTextArea
            aria-label={t("endpoints.title")}
            placeholder={t("endpoints.placeholder")}
            value={value}
            rows={8}
            variant={disabled ? "disabled" : "primary"}
            onChange={(event) => onChange(event.target.value)}
          />
          {lineErrors.map((error) => (
            <InputErrorText key={`${error.line}-${error.message}`}>
              {t("endpoints.lineError", {
                line: error.line + 1,
                text: lines[error.line] ?? "",
                message: error.message,
              })}
            </InputErrorText>
          ))}
        </Section>
      ) : (
        <Section gap={2} alignItems="stretch" height="auto">
          <Section
            flexDirection="row"
            gap={2}
            alignItems="center"
            height="auto"
          >
            <div className="w-28 shrink-0">
              <Text as="p" font="secondary-body" color="text-03">
                {t("endpoints.methodLabel")}
              </Text>
            </div>
            <div className="flex-1 min-w-0">
              <Text as="p" font="secondary-body" color="text-03">
                {t("endpoints.pathLabel")}
              </Text>
            </div>
            <div className="flex-1 min-w-0">
              <Text as="p" font="secondary-body" color="text-03">
                {t("endpoints.nameLabel")}
              </Text>
            </div>
            <div className="w-7 shrink-0" />
          </Section>
          {rows.map((row, index) => {
            const rowErrors = errorsByLine.get(index) ?? [];
            const canRemove =
              rows.length > 1 || serializeEndpointRow(row) !== "";
            return (
              <Section key={row.id} gap={1} alignItems="stretch" height="auto">
                <Section
                  flexDirection="row"
                  gap={2}
                  alignItems="center"
                  height="auto"
                >
                  <div className="w-28 shrink-0">
                    <InputSingleSelect
                      aria-label={t("endpoints.method", { index: index + 1 })}
                      placeholder={t("endpoints.methodLabel")}
                      value={row.method ?? ""}
                      disabled={disabled}
                      options={HTTP_METHODS.map((method) => ({
                        value: method,
                        title: method,
                      }))}
                      onValueChange={(next) => {
                        const picked = HTTP_METHODS.find((m) => m === next);
                        if (picked) updateRow(index, { method: picked });
                      }}
                    />
                  </div>
                  <div className="flex-1 min-w-0">
                    <InputTypeIn
                      aria-label={t("endpoints.path", { index: index + 1 })}
                      placeholder={t("endpoints.pathPlaceholder")}
                      value={row.path}
                      variant={disabled ? "disabled" : "primary"}
                      onChange={(event) =>
                        updateRow(index, { path: event.target.value })
                      }
                    />
                  </div>
                  <div className="flex-1 min-w-0">
                    <InputTypeIn
                      aria-label={t("endpoints.name", { index: index + 1 })}
                      placeholder={t("endpoints.namePlaceholder")}
                      value={row.name}
                      variant={disabled ? "disabled" : "primary"}
                      onChange={(event) =>
                        updateRow(index, { name: event.target.value })
                      }
                    />
                  </div>
                  <Button
                    type="button"
                    size="sm"
                    prominence="tertiary"
                    icon={SvgTrash}
                    disabled={disabled || !canRemove}
                    aria-label={t("endpoints.remove", { index: index + 1 })}
                    onClick={() => removeRow(index)}
                  />
                </Section>
                {rowErrors.map((error) => (
                  <InputErrorText key={`${error.line}-${error.message}`}>
                    {error.message}
                  </InputErrorText>
                ))}
              </Section>
            );
          })}
          {extraErrors.map((error) => (
            <InputErrorText key={`${error.line}-${error.message}`}>
              {t("endpoints.lineError", {
                line: error.line + 1,
                text: lines[error.line] ?? "",
                message: error.message,
              })}
            </InputErrorText>
          ))}
          <Section alignItems="start" height="auto">
            <Button
              type="button"
              size="sm"
              prominence="secondary"
              icon={SvgPlus}
              disabled={disabled}
              onClick={addRow}
            >
              {t("endpoints.add")}
            </Button>
          </Section>
        </Section>
      )}
    </InputVertical>
  );
}
