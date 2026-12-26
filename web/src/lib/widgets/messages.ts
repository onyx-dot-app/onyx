import {
  parseWidgetPayload,
  type WidgetMessage,
} from "@onyx-ai/shared/widgets";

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
  return parseWidgetPayload(event.data, secret, URL);
}
