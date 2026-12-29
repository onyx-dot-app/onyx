"use client";

import { createContext, useContext } from "react";
import type { ExtraProps } from "react-markdown";
import type { Element, ElementContent } from "hast";
import { CodeBlockBody } from "@/lib/timeline/components/bodies/CodeBlockBody";
import { parseCodeFence } from "@onyx-ai/shared/utils";
import { cn } from "@opal/utils";
import { MermaidBlock } from "@/lib/answerText/mermaidBlock";
import { readMermaidFenceState } from "@/lib/answerText/remarkMermaidFences";

/** The markdown still grows: code blocks keep their last line plain. */
export const StreamingCodeContext = createContext(false);

export function textOf(nodes: ElementContent[]): string {
  return nodes
    .map((node) =>
      node.type === "text"
        ? node.value
        : node.type === "element"
          ? textOf(node.children)
          : ""
    )
    .join("");
}

interface AnswerCodeBlockProps extends React.ComponentProps<"pre">, ExtraProps {
  /** Set by a rehype plug-in on `pre`, such as the change marks. */
  "data-library-change"?: string;
}

/**
 * A fenced code block: the `pre` around one `code`. It keeps the classes
 * and the change mark that a plug-in put on `pre`.
 */
export function AnswerCodeBlock({
  node,
  className,
  "data-library-change": change,
}: AnswerCodeBlockProps) {
  const streaming = useContext(StreamingCodeContext);
  const code = node?.children.find(
    (child): child is Element =>
      child.type === "element" && child.tagName === "code"
  );
  const codeClasses = code?.properties.className;
  const languageClass = Array.isArray(codeClasses)
    ? codeClasses.find(
        (name): name is string =>
          typeof name === "string" && name.startsWith("language-")
      )
    : undefined;
  const { language, fileName } = parseCodeFence(
    languageClass?.slice("language-".length),
    code?.data?.meta ?? undefined
  );
  const source = code ? textOf(code.children).replace(/\n$/, "") : "";
  const mermaid = readMermaidFenceState(code?.properties.dataMermaid);
  return (
    // -mx-2 steps the panel out to the chat flow rail, as the run cards do.
    <div
      data-testid="answer-code-block"
      data-library-change={change}
      className={cn("not-prose -mx-2", className)}
    >
      {mermaid ? (
        <MermaidBlock
          source={source}
          open={mermaid === "open"}
          streaming={streaming}
          fileName={fileName}
        />
      ) : (
        <CodeBlockBody
          code={source}
          language={language}
          fileName={fileName}
          streaming={streaming}
        />
      )}
    </div>
  );
}

/** Inline code. Fenced blocks never reach it: `pre` renders them whole. */
export function InlineCode({
  children,
}: React.ComponentProps<"code"> & ExtraProps) {
  return (
    <code
      dir="ltr"
      data-testid="code-block"
      className="font-mono text-inherit bg-background-tint-02 rounded-sm text-[0.9em] font-normal whitespace-pre-wrap wrap-anywhere px-[0.2em] before:content-none after:content-none"
    >
      {children}
    </code>
  );
}
