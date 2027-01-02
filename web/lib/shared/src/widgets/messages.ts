/** The frame's height range, in pixels. Taller content scrolls inside. */
export const WIDGET_MIN_HEIGHT = 80;
export const WIDGET_MAX_HEIGHT = 1600;

/** The most characters a visual's message to the chat can have. */
export const WIDGET_PROMPT_MAX_CHARACTERS = 4000;

// Longer payloads are refused before any other work.
const MAX_RAW_PROMPT_CHARACTERS = 4 * WIDGET_PROMPT_MAX_CHARACTERS;

// Code points that show nothing or reorder text: format characters (zero
// width, direction marks, tags), other default-ignorable ones (variation
// selectors, fillers), and controls other than tab and line feed. Without
// them, the text a user reads is the text that is sent.
const INVISIBLE = /[\p{Cf}\p{Default_Ignorable_Code_Point}]|(?![\t\n])\p{Cc}/gu;

/** A name of a hosted page's saved value, as the server checks it. It is one
 * path segment of the value's route, and never "." or "..". */
export const PAGE_DATA_NAME = /^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$/;

/** The most characters the JSON of one saved value can have. The server
 * counts bytes, which are never fewer. */
export const PAGE_DATA_VALUE_MAX_CHARACTERS = 5 * 1024 * 1024;

/** A name of a hosted page's data request, as the server checks it. */
export const PAGE_REQUEST_NAME = /^[a-z][a-z0-9_]{0,63}$/;

/** A plain file name, never a path. */
const CSV_NAME = /^[\w-]{1,64}\.csv$/;

/** A hosted page's call of one of its data requests, by name. The answer
 * carries its `id`, which the page counts with those of its saved data. */
export interface PageRequestCall {
  type: "runRequest";
  id: number;
  name: string;
}

/** A hosted page's request for its saved data. The answer carries its `id`. */
export type PageDataRequest =
  | { type: "listData"; id: number }
  | { type: "getData"; id: number; name: string }
  /** `revision`: the revision that the page read, null for a new name. */
  | {
      type: "setData";
      id: number;
      name: string;
      json: string;
      revision: number | null;
    }
  | { type: "deleteData"; id: number; name: string; revision: number };

/** A message from a visual's frame to the chat page. */
export type WidgetMessage =
  | PageDataRequest
  | PageRequestCall
  | { type: "ready" }
  /** `drawn`: the content has a height, so the visual shows something. */
  | { type: "size"; height: number; drawn: boolean }
  | { type: "alive" }
  | { type: "leaving" }
  | { type: "error" }
  | { type: "unavailable" }
  /** The values that the user set in an answer card, as the frame wrote them. */
  | { type: "cardState"; json: string }
  /** A chart's data, for the app to save. */
  | { type: "csv"; name: string; text: string; keyboard?: true }
  | { type: "prompt"; text: string; keyboard?: true }
  | { type: "link"; url: string; keyboard?: true };

/** The longest link a visual can ask to open. */
const MAX_LINK_CHARACTERS = 2048;

export const WIDGET_PROMPT_INTERVAL_MS = 1000;

/**
 * The text of a message that a visual sends as the user: what the user can
 * read, with blank runs collapsed. Null when it is empty or too long.
 */
export function cleanWidgetPrompt(text: string): string | null {
  if (text.length > MAX_RAW_PROMPT_CHARACTERS) return null;
  const cleaned = text
    .replace(/\r\n?/g, "\n")
    .replace(INVISIBLE, "")
    .replace(/[ \t]+/g, " ")
    .replace(/ ?\n ?/g, "\n")
    .replace(/\n{3,}/g, "\n\n")
    .trim();
  return cleaned.length === 0 || cleaned.length > WIDGET_PROMPT_MAX_CHARACTERS
    ? null
    : cleaned;
}

/** Validate a bridge payload. Both hosts supply their platform URL parser. */
export function parseWidgetPayload(
  // oxlint-disable-next-line anti-slop/no-unknown-parameters -- Validates untrusted frame messages at the I/O boundary.
  data: unknown,
  secret: string,
  URLConstructor: new (url: string) => { protocol: string; href: string }
): WidgetMessage | null {
  if (typeof data !== "object" || data === null || Array.isArray(data))
    return null;
  // SAFETY: a non-null object that is not an array; each field is checked
  // before use.
  const fields = data as {
    secret?: unknown;
    type?: unknown;
    text?: unknown;
    url?: unknown;
    height?: unknown;
    keyboard?: unknown;
    id?: unknown;
    name?: unknown;
    json?: unknown;
    revision?: unknown;
  };
  if (fields.secret !== secret) return null;
  const keys = Object.keys(fields);
  const hasKeys = (...expected: string[]) =>
    keys.length === expected.length + 1 &&
    expected.every((key) => keys.includes(key));
  const keyboard = fields.keyboard === true ? { keyboard: true as const } : {};
  switch (fields.type) {
    case "ready":
    case "alive":
    case "leaving":
    case "unavailable":
    case "error":
      return hasKeys("type") ? { type: fields.type } : null;
    case "size": {
      const { height } = fields;
      if (
        !hasKeys("type", "height") ||
        typeof height !== "number" ||
        !Number.isFinite(height)
      )
        return null;
      return {
        type: "size",
        height: Math.min(
          WIDGET_MAX_HEIGHT,
          Math.max(WIDGET_MIN_HEIGHT, Math.ceil(height))
        ),
        drawn: height > 0,
      };
    }
    case "prompt": {
      const { text } = fields;
      if (
        !hasKeys("type", "text", ...Object.keys(keyboard)) ||
        typeof text !== "string"
      )
        return null;
      const cleaned = cleanWidgetPrompt(text);
      return cleaned === null
        ? null
        : { type: "prompt", text: cleaned, ...keyboard };
    }
    case "link": {
      const { url } = fields;
      if (
        !hasKeys("type", "url", ...Object.keys(keyboard)) ||
        typeof url !== "string" ||
        url.length > MAX_LINK_CHARACTERS
      )
        return null;
      let parsed;
      try {
        parsed = new URLConstructor(url.replace(INVISIBLE, "").trim());
      } catch {
        return null;
      }
      // Web pages only: no script, data or other schemes.
      if (parsed.protocol !== "https:" && parsed.protocol !== "http:")
        return null;
      return { type: "link", url: parsed.href, ...keyboard };
    }
    case "cardState": {
      const { json } = fields;
      return hasKeys("type", "json") && typeof json === "string"
        ? { type: "cardState", json }
        : null;
    }
    case "csv": {
      const { name, text } = fields;
      return hasKeys("type", "name", "text", ...Object.keys(keyboard)) &&
        typeof name === "string" &&
        CSV_NAME.test(name) &&
        typeof text === "string"
        ? { type: "csv", name, text, ...keyboard }
        : null;
    }
    case "listData": {
      const { id } = fields;
      return hasKeys("type", "id") && isCount(id)
        ? { type: "listData", id }
        : null;
    }
    case "getData": {
      const { id, name } = fields;
      return hasKeys("type", "id", "name") && isCount(id) && isDataName(name)
        ? { type: "getData", id, name }
        : null;
    }
    case "setData": {
      const { id, name, json, revision } = fields;
      if (
        !hasKeys("type", "id", "name", "json", "revision") ||
        !isCount(id) ||
        !isDataName(name) ||
        typeof json !== "string" ||
        json.length > PAGE_DATA_VALUE_MAX_CHARACTERS ||
        !(revision === null || isCount(revision))
      )
        return null;
      return { type: "setData", id, name, json, revision };
    }
    case "deleteData": {
      const { id, name, revision } = fields;
      return hasKeys("type", "id", "name", "revision") &&
        isCount(id) &&
        isDataName(name) &&
        isCount(revision)
        ? { type: "deleteData", id, name, revision }
        : null;
    }
    case "runRequest": {
      const { id, name } = fields;
      return hasKeys("type", "id", "name") &&
        isCount(id) &&
        typeof name === "string" &&
        PAGE_REQUEST_NAME.test(name)
        ? { type: "runRequest", id, name }
        : null;
    }
    default:
      return null;
  }
}

function isCount(value: unknown): value is number {
  return typeof value === "number" && Number.isSafeInteger(value) && value >= 0;
}

function isDataName(value: unknown): value is string {
  return typeof value === "string" && PAGE_DATA_NAME.test(value);
}
