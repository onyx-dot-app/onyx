/** The frame's height range, in pixels. Taller content scrolls inside. */
export const WIDGET_MIN_HEIGHT = 80;
export const WIDGET_MAX_HEIGHT = 1600;

/** The most characters a visual's message to the chat can have. */
export const WIDGET_PROMPT_MAX_CHARACTERS = 4000;

// Longer payloads are refused before any other work.
const MAX_RAW_PROMPT_CHARACTERS = 4 * WIDGET_PROMPT_MAX_CHARACTERS;
const MAX_ERROR_CHARACTERS = 2000;
const MAX_ERROR_LINE_CHARACTERS = 200;

// Code points that show nothing or reorder text: controls other than tab and
// line feed, soft hyphen and other invisible marks, zero-width characters,
// direction marks, overrides and isolates, invisible operators, variation
// selectors, the byte order mark, and Unicode tag characters. Without them,
// the text a user reads is the text that is sent.
const INVISIBLE_RANGES: ReadonlyArray<readonly [number, number]> = [
  [0x0000, 0x0008],
  [0x000b, 0x001f],
  [0x007f, 0x009f],
  [0x00ad, 0x00ad],
  [0x034f, 0x034f],
  [0x061c, 0x061c],
  [0x115f, 0x1160],
  [0x17b4, 0x17b5],
  [0x180b, 0x180f],
  [0x200b, 0x200f],
  [0x202a, 0x202e],
  [0x2060, 0x206f],
  [0x3164, 0x3164],
  [0xfe00, 0xfe0f],
  [0xfeff, 0xfeff],
  [0xffa0, 0xffa0],
  [0xfff0, 0xfffb],
  [0xe0000, 0xe0fff],
];

function withoutInvisible(text: string): string {
  return Array.from(text)
    .filter((character) => {
      const point = character.codePointAt(0) ?? 0;
      return !INVISIBLE_RANGES.some(
        ([first, last]) => point >= first && point <= last
      );
    })
    .join("");
}

/** A message from a visual's frame to the chat page. */
export type WidgetMessage =
  | { type: "ready" }
  | { type: "size"; height: number }
  | { type: "error"; message: string }
  | { type: "prompt"; text: string };

/**
 * The message that `event` carries from the visual in `frame`, or null for
 * any other sender, an unknown type, a wrong shape or a payload too large.
 * A height comes back within the frame's range, an error as its first line,
 * and a prompt as plain text without invisible characters, 1 to
 * `WIDGET_PROMPT_MAX_CHARACTERS` long.
 */
export function parseWidgetMessage(
  event: Pick<MessageEvent, "source" | "origin" | "data">,
  frame: Window | null | undefined
): WidgetMessage | null {
  // A sandboxed frame without `allow-same-origin` has the origin "null".
  if (!frame || event.source !== frame || event.origin !== "null") return null;
  const data: unknown = event.data;
  if (typeof data !== "object" || data === null || Array.isArray(data))
    return null;
  // SAFETY: a non-null object that is not an array; each field is checked
  // before use.
  const fields = data as Record<string, unknown>;
  const keys = Object.keys(fields);
  const hasKeys = (...expected: string[]) =>
    keys.length === expected.length &&
    expected.every((key) => keys.includes(key));
  switch (fields.type) {
    case "ready":
      return hasKeys("type") ? { type: "ready" } : null;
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
      };
    }
    case "error": {
      const { message } = fields;
      if (
        !hasKeys("type", "message") ||
        typeof message !== "string" ||
        message.length > MAX_ERROR_CHARACTERS
      )
        return null;
      return {
        type: "error",
        message: (withoutInvisible(message).trim().split("\n")[0] ?? "").slice(
          0,
          MAX_ERROR_LINE_CHARACTERS
        ),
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
      const cleaned = withoutInvisible(text.replace(/\r\n?/g, "\n")).trim();
      if (cleaned.length === 0 || cleaned.length > WIDGET_PROMPT_MAX_CHARACTERS)
        return null;
      return { type: "prompt", text: cleaned };
    }
    default:
      return null;
  }
}
