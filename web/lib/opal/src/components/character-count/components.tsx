"use client";

import "@opal/components/character-count/styles.css";
import { Text } from "@opal/components";
import { useOpalStrings } from "@opal/strings";

type CharacterCountStatus = "default" | "limit" | "over";

const STATUS_COLORS = {
  default: "text-03",
  limit: "status-warning-05",
  over: "status-error-05",
} as const;

const SIZE_FONTS = {
  secondary: "secondary-body",
  "main-ui": "main-ui-body",
} as const;

interface CharacterCountProps {
  /** The text of the field. Its length is the count, in the units that the
   *  `maxLength` of an input counts. */
  value: string | null | undefined;
  /** The most characters that the field takes. */
  limit: number;
  /** Text size. Defaults to `"secondary"`. */
  sizePreset?: keyof typeof SIZE_FONTS;
}

/**
 * How many characters a field holds, out of its limit, e.g. "(12/500
 * characters)". It turns to the warning colour when the text reaches the
 * limit and to the error colour when the text is over it, and tells a screen
 * reader at those two moments only.
 */
function CharacterCount({
  value,
  limit,
  sizePreset = "secondary",
}: CharacterCountProps) {
  const strings = useOpalStrings();
  const count = value?.length ?? 0;
  const status: CharacterCountStatus =
    count > limit ? "over" : count === limit && limit > 0 ? "limit" : "default";

  return (
    <span className="opal-character-count" data-status={status}>
      <Text font={SIZE_FONTS[sizePreset]} color={STATUS_COLORS[status]}>
        {strings.characterCount(count, limit)}
      </Text>
      {/* The region is always there, so a screen reader reads a message when
          it shows. A message has no count in it, so it changes only when
          the state does, not at each key. */}
      <span className="sr-only" aria-live="polite">
        {status === "over"
          ? strings.characterCountOver(limit)
          : status === "limit"
            ? strings.characterCountLimitReached(limit)
            : ""}
      </span>
    </span>
  );
}

export { CharacterCount, type CharacterCountProps, type CharacterCountStatus };
