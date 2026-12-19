import { Section } from "@opal/layouts";
import { cn } from "@opal/utils";
import {
  RESPONSE_CURSOR_ANCHOR_ATTRIBUTE,
  STREAMING_CURSOR_CLASS_NAME,
} from "@/lib/rehypeStreamingCursor";
import {
  RESPONSE_CURSOR_KEY,
  type ResponseItem,
} from "@/lib/timeline/components/Response";

interface ResponseCursorAnchorProps {
  /**
   * A waiting `slot` or `text`. The cursor glides when it moves between the
   * two, and follows text at once.
   */
  kind?: "slot" | "text";
  className?: string;
}

/**
 * Marks where the response's one cursor sits (see `Response`). It has the
 * cursor's box, so the cursor lands where an inline cursor would be.
 */
export function ResponseCursorAnchor({
  kind = "text",
  className,
}: ResponseCursorAnchorProps) {
  return (
    <span
      aria-hidden
      {...{ [RESPONSE_CURSOR_ANCHOR_ATTRIBUTE]: kind }}
      className={cn(STREAMING_CURSOR_CLASS_NAME, "invisible", className)}
    />
  );
}

/**
 * The slot the cursor waits in while a turn works with nothing streaming:
 * after a send, before the first packet, and under a run, between its
 * steps. It is one run header tall, so a run
 * card takes its place without a jump; text that takes its place carries the
 * cursor on.
 *
 * Inside `ResponseInset` (which aligns to the step row's icon box), the slot
 * punches in past the icon box's padding plus the ~1px glyph inset so the
 * cursor aligns with the visible step icon.
 */
export function ResponseCursor() {
  return (
    <Section flexDirection="row" justifyContent="start" height={2.25} gap={0}>
      <ResponseCursorAnchor
        kind="slot"
        className="ms-[calc(var(--padding-icon-2)+1px)]"
      />
    </Section>
  );
}

/**
 * The cursor slot as a response item. A send mounts the response with the
 * slot already in it, so its space opens rather than snapping. A `hidden`
 * item holds the cursor's place without showing it.
 */
export function responseCursorItem({
  hidden = false,
}: { hidden?: boolean } = {}): ResponseItem {
  return {
    kind: "text",
    key: RESPONSE_CURSOR_KEY,
    node: hidden ? (
      <span hidden {...{ [RESPONSE_CURSOR_ANCHOR_ATTRIBUTE]: "hidden" }} />
    ) : (
      <ResponseCursor />
    ),
    appear: true,
  };
}

export default ResponseCursor;
