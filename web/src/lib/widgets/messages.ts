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
  | { type: "prompt"; text: string }
  | { type: "link"; url: string };

/** The longest link a visual can ask to open. */
const MAX_LINK_CHARACTERS = 2048;

/**
 * The message that `event` carries from the bridge of the visual in `frame`,
 * or null for any other sender, a message without the frame's `secret`, an
 * unknown type, a wrong shape or a payload too large. A height comes back
 * within the frame's range, and a prompt as plain text without invisible
 * characters, with runs of spaces and blank lines collapsed, 1 to
 * `WIDGET_PROMPT_MAX_CHARACTERS` long.
 */
export function parseWidgetMessage(
  event: Pick<MessageEvent, "source" | "origin" | "data">,
  frame: Window | null | undefined,
  secret: string
): WidgetMessage | null {
  // A sandboxed frame without `allow-same-origin` has the origin "null".
  if (!frame || event.source !== frame || event.origin !== "null") return null;
  const data: unknown = event.data;
  if (typeof data !== "object" || data === null || Array.isArray(data))
    return null;
  // SAFETY: a non-null object that is not an array; each field is checked
  // before use.
  const fields = data as Record<string, unknown>;
  if (fields.secret !== secret) return null;
  const keys = Object.keys(fields);
  const hasKeys = (...expected: string[]) =>
    keys.length === expected.length + 1 &&
    expected.every((key) => keys.includes(key));
  switch (fields.type) {
    case "ready":
    case "alive":
    case "leaving":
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
        !hasKeys("type", "text") ||
        typeof text !== "string" ||
        text.length > MAX_RAW_PROMPT_CHARACTERS
      )
        return null;
      const cleaned = text
        .replace(/\r\n?/g, "\n")
        .replace(INVISIBLE, "")
        .replace(/[ \t]+/g, " ")
        .replace(/ ?\n ?/g, "\n")
        .replace(/\n{3,}/g, "\n\n")
        .trim();
      if (cleaned.length === 0 || cleaned.length > WIDGET_PROMPT_MAX_CHARACTERS)
        return null;
      return { type: "prompt", text: cleaned };
    }
    case "link": {
      const { url } = fields;
      if (
        !hasKeys("type", "url") ||
        typeof url !== "string" ||
        url.length > MAX_LINK_CHARACTERS
      )
        return null;
      let parsed: URL;
      try {
        parsed = new URL(url.replace(INVISIBLE, "").trim());
      } catch {
        return null;
      }
      // Web pages only: no script, data or other schemes.
      if (parsed.protocol !== "https:" && parsed.protocol !== "http:")
        return null;
      return { type: "link", url: parsed.href };
    }
    default:
      return null;
  }
}
