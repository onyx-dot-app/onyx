"use client";

import { Text } from "@opal/components";
import { Section } from "@opal/layouts";
import { markdown } from "@opal/utils";

const SECTION_HEADING = /^(?:\*\*([^*\n]+)\*\*|#{1,6}[ \t]+(.+))$/;
const CODE_FENCE = /^ {0,3}(`{3,}|~{3,})([^\n]*)$/;

export interface ThinkingSection {
  heading: string | null;
  body: string;
}

function cleanHeading(raw: string): string {
  const collapsed = raw.replace(/\s+/g, " ").trim();
  const boldMatch = /^\*\*([^*\n]+)\*\*$/.exec(collapsed);
  return boldMatch?.[1]?.trim() ?? collapsed;
}

/**
 * Prevents CommonMark block-level syntax (e.g. `2. Verify results` or
 * `- Summary`) at the start of a single-line heading from being parsed as a
 * list or blockquote inside `InlineMarkdown`.
 */
function escapeHeadingBlockSyntax(heading: string): string {
  return heading
    .replace(/^(\d+)([.)])(?=[ \t]|$)/, "$1\\$2")
    .replace(/^([-*+>])(?=[ \t]|$)/, "\\$1");
}

/**
 * Splits reasoning into sections (each optionally opening with a standalone
 * bold line or markdown heading), keeping fenced code blocks intact so
 * `# comment` lines inside code are not treated as headings. Each section's
 * body stays intact as one markdown string so lists and reference links parse
 * together.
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
  let currentHeading: string | null = null;
  let bodyLines: string[] = [];
  let hasSection = false;
  let openFence: string | null = null;

  const flushSection = () => {
    const body = bodyLines.join("\n").trim();
    bodyLines = [];
    if (!hasSection && !body) return;
    sections.push({ heading: currentHeading, body });
    currentHeading = null;
    hasSection = false;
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
      bodyLines.push(line);
      continue;
    }

    if (openFence !== null) {
      bodyLines.push(line);
      continue;
    }

    // While streaming, an unclosed last line of bold text can still grow into
    // a sentence ("**Note:** the user..."), so wait for a newline or end.
    const isUnclosedStreamingLine =
      isStreaming && i === lastLineIndex && !hasTrailingNewline;
    const headingMatch =
      trimmed !== "" && !isUnclosedStreamingLine
        ? SECTION_HEADING.exec(trimmed)
        : null;
    const heading = headingMatch
      ? cleanHeading(headingMatch[1] ?? headingMatch[2] ?? "")
      : "";

    if (heading) {
      flushSection();
      currentHeading = heading;
      hasSection = true;
      continue;
    }

    bodyLines.push(line);
  }

  flushSection();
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
 * (`secondary-action` in `text-04`) paired with markdown body blocks
 * (`secondary-body` in `text-03`).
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
                {markdown(escapeHeadingBlockSyntax(section.heading))}
              </Text>
            )}
            {section.body && (
              <div className="[&>div>*+*]:mt-2">
                <Text as="div" font="secondary-body" color="text-03">
                  {markdown(section.body)}
                </Text>
              </div>
            )}
          </Section>
        ))}
      </Section>
    </div>
  );
}
