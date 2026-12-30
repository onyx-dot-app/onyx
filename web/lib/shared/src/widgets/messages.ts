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

/** A message from a visual's frame to the chat page. */
export type WidgetMessage =
  | { type: "ready" }
  /** `drawn`: the content has a height, so the visual shows something. */
  | { type: "size"; height: number; drawn: boolean }
  | { type: "alive" }
  | { type: "leaving" }
  | { type: "error" }
  | { type: "unavailable" }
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
    default:
      return null;
  }
}
