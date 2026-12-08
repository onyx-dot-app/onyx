"use client";

import { Text } from "@opal/components";
import { Section } from "@opal/layouts";
import { markdown } from "@opal/utils";

/**
 * Splits off a leading bold line ("**Checking the notes**"), the heading a
 * model often starts a reasoning block with. Without one, the heading is null.
 */
function splitBoldHeading(text: string): {
  heading: string | null;
  rest: string;
} {
  const trimmed = text.trim();
  const match = trimmed.match(/^\*\*([^*\n]+)\*\*\s*(?:\n|$)/);
  if (!match || !match[1]) return { heading: null, rest: trimmed };
  return {
    heading: match[1].trim(),
    rest: trimmed.slice(match[0].length).trim(),
  };
}

interface ThinkingBodyProps {
  /** The whole reasoning. */
  content: string;
  /** The reasoning shown in the body, without the step's title. */
  displayContent: string;
  isStreaming: boolean;
}

/**
 * The body of a thinking step: a leading bold heading the model wrote, then
 * the reasoning (markdown, `secondary-body` in `text-03`). Both are generated
 * text, so both are plain `Text`.
 */
export function ThinkingBody({ displayContent }: ThinkingBodyProps) {
  const { heading, rest } = splitBoldHeading(displayContent);

  return (
    <div className="ps-(--timeline-common-text-padding)">
      <Section alignItems="stretch" gap={0} height="fit">
        {heading && (
          <Text as="p" font="secondary-action" color="text-04">
            {heading}
          </Text>
        )}
        {rest && (
          <Text as="p" font="secondary-body" color="text-03">
            {markdown(rest)}
          </Text>
        )}
      </Section>
    </div>
  );
}
