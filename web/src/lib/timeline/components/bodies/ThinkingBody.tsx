"use client";

import { Text } from "@opal/components";
import { Section } from "@opal/layouts";
import { markdown } from "@opal/utils";

const SECTION_HEADING = /^(?:\*\*([^*\n]+)\*\*|#{1,6}[ \t]+(.+))$/;
const CODE_FENCE = /^ {0,3}(`{3,}|~{3,})([^\n]*)$/;

export interface ThinkingSection {
  heading: string | null;
  paragraphs: string[];
}

function cleanHeading(raw: string): string {
  return raw.replace(/[*_`]/g, "").replace(/\s+/g, " ").trim();
}

/**
 * Splits reasoning into sections (each optionally opening with a standalone
 * bold line or markdown heading) and blank-line-separated paragraphs, keeping
 * fenced code blocks intact so `# comment` lines and blank lines inside code
 * are not treated as headings or paragraph breaks.
 */
export function parseThinkingSections(
  text: string,
  isStreaming = false
): ThinkingSection[] {
  const normalized = text.replace(/\r\n/g, "\n");
  if (!normalized.trim()) return [];

  const hasTrailingNewline = normalized.endsWith("\n");
  const lines = normalized.split("\n");
  const lastLineIndex = lines.length - 1;

  const sections: ThinkingSection[] = [];
  let current: ThinkingSection | null = null;
  let paragraphLines: string[] = [];
  let openFence: string | null = null;

  const flushParagraph = () => {
    if (paragraphLines.length === 0) return;
    const paragraph = paragraphLines.join("\n").trim();
    paragraphLines = [];
    if (!paragraph) return;
    if (current === null) {
      current = { heading: null, paragraphs: [] };
      sections.push(current);
    }
    current.paragraphs.push(paragraph);
  };

  for (let i = 0; i < lines.length; i++) {
    const line = lines[i] ?? "";
    const trimmed = line.trim();

    const fenceMatch = CODE_FENCE.exec(line);
    if (fenceMatch) {
      const fence = fenceMatch[1] ?? "";
      const trailing = (fenceMatch[2] ?? "").trim();
      if (openFence === null) {
        openFence = fence;
      } else if (
        fence[0] === openFence[0] &&
        fence.length >= openFence.length &&
        !trailing
      ) {
        openFence = null;
      }
      paragraphLines.push(line);
      continue;
    }

    if (openFence !== null) {
      paragraphLines.push(line);
      continue;
    }

    if (trimmed === "") {
      flushParagraph();
      continue;
    }

    // While streaming, an unclosed last line of bold text can still grow into
    // a sentence ("**Note:** the user..."), so wait for a newline or end.
    const isUnclosedStreamingLine =
      isStreaming && i === lastLineIndex && !hasTrailingNewline;
    const headingMatch = !isUnclosedStreamingLine
      ? SECTION_HEADING.exec(trimmed)
      : null;
    const heading = headingMatch
      ? cleanHeading(headingMatch[1] ?? headingMatch[2] ?? "")
      : "";

    if (heading) {
      flushParagraph();
      current = { heading, paragraphs: [] };
      sections.push(current);
      continue;
    }

    paragraphLines.push(line);
  }

  flushParagraph();
  return sections;
}

interface ThinkingBodyProps {
  /** The whole reasoning. */
  content: string;
  /** The reasoning shown in the body, without the step's title. */
  displayContent: string;
  isStreaming: boolean;
}

/**
 * The body of a thinking step: optional bold/markdown section headings
 * (`secondary-action` in `text-04`) paired with blank-line-separated markdown
 * paragraphs (`secondary-body` in `text-03`).
 */
export function ThinkingBody({
  displayContent,
  isStreaming,
}: ThinkingBodyProps) {
  const sections = parseThinkingSections(displayContent, isStreaming);

  return (
    <div className="ps-(--timeline-common-text-padding)">
      <Section alignItems="stretch" gap={3} height="fit">
        {sections.map((section, sectionIndex) => (
          <Section key={sectionIndex} alignItems="stretch" gap={1} height="fit">
            {section.heading && (
              <Text as="p" font="secondary-action" color="text-04">
                {section.heading}
              </Text>
            )}
            {section.paragraphs.length > 0 && (
              <Section alignItems="stretch" gap={2} height="fit">
                {section.paragraphs.map((paragraph, paragraphIndex) => (
                  <Text
                    key={paragraphIndex}
                    as="p"
                    font="secondary-body"
                    color="text-03"
                  >
                    {markdown(paragraph)}
                  </Text>
                ))}
              </Section>
            )}
          </Section>
        ))}
      </Section>
    </div>
  );
}
