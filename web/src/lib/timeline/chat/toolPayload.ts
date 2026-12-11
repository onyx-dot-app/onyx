import { isJsonObject, type JsonObject, type JsonValue } from "@/lib/json";

const MAX_FIELDS = 8;
const MAX_FIELD_LENGTH = 120;

export type ToolField = [key: string, value: string | number | boolean];

function isShortLine(value: string): boolean {
  return value.length <= MAX_FIELD_LENGTH && !/[\r\n]/.test(value);
}

/** A flat object of short strings, numbers and booleans as key/value rows,
 * or null for any other payload. */
export function flatFields(payload: JsonValue | undefined): ToolField[] | null {
  if (!isJsonObject(payload)) return null;
  const entries = Object.entries(payload);
  if (entries.length === 0 || entries.length > MAX_FIELDS) return null;
  const fields: ToolField[] = [];
  for (const [key, value] of entries) {
    if (
      !isShortLine(key) ||
      !(
        typeof value === "number" ||
        typeof value === "boolean" ||
        (typeof value === "string" && isShortLine(value))
      )
    ) {
      return null;
    }
    fields.push([key, value]);
  }
  return fields;
}

/** An MCP tool's own output, taken out of the one-key object the backend
 * sends it in: `error` for a failed call, `tool_result` or
 * `structured_content` for any other. A failed call's `error` can hold the
 * same object as a result. `media` is left out: its notes of saved files
 * show as the files' own links, and `omittedMedia` gives the others. An API
 * tool's response has no such object, so pass only an MCP tool's payload. */
export function toolOutput(
  payload: JsonValue | undefined,
  failed: boolean
): JsonValue | undefined {
  if (!isJsonObject(payload)) return payload;
  if (!failed) return resultOutput(payload);
  const keys = Object.keys(payload);
  if (keys.length !== 1 || keys[0] !== "error") return payload;
  const error = payload.error;
  return isJsonObject(error) ? resultOutput(error) : error;
}

/** The `media` notes of an MCP tool's payload for the blocks that the
 * backend did not save as files, such as
 * "image image/png omitted: the server sent invalid base64". */
export function omittedMedia(
  payload: JsonValue | undefined,
  failed: boolean
): string[] {
  if (!isJsonObject(payload)) return [];
  const result = failed ? payload.error : payload;
  if (!isJsonObject(result) || !Array.isArray(result.media)) return [];
  return result.media.filter(
    (note): note is string =>
      typeof note === "string" && note.includes(" omitted: ")
  );
}

function resultOutput(payload: JsonObject): JsonValue {
  const { media, ...rest } = payload;
  const shown = media === undefined ? payload : rest;
  const keys = Object.keys(shown);
  const [key] = keys;
  if (
    keys.length !== 1 ||
    key === undefined ||
    !["tool_result", "structured_content"].includes(key)
  )
    return shown;
  const value = shown[key] ?? null;
  // A structured null or blank string is a value, unlike no structured
  // content: show it as its JSON so that it does not read as empty.
  if (
    key === "structured_content" &&
    (value === null || (typeof value === "string" && value.trim() === ""))
  )
    return JSON.stringify(value);
  return value;
}

/** Whether a payload shows nothing: no value, blank text, `{}` or `[]`. */
export function isEmptyPayload(payload: JsonValue | undefined): boolean {
  if (payload === null || payload === undefined) return true;
  if (typeof payload === "string") return payload.trim() === "";
  if (Array.isArray(payload)) return payload.length === 0;
  if (typeof payload === "object") return Object.keys(payload).length === 0;
  return false;
}

/**
 * Whether a response only repeats the request: each of its fields has the same
 * key and value as a request field. Keys count, so `{count: 3}` after
 * `{limit: 3}` is a real answer.
 */
export function isEcho(
  response: ToolField[] | null,
  request: ToolField[] | null
): boolean {
  if (!response || !request) return false;
  const sent = new Map(request);
  return response.every(([key, value]) => sent.get(key) === value);
}
