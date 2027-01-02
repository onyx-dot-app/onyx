"use client";
import dynamic from "next/dynamic";

import { createContext, useContext } from "react";
import type { ExtraProps } from "react-markdown";
import type { Element, ElementContent } from "hast";
import { CodeBlockBody } from "@/lib/timeline/components/bodies/CodeBlockBody";
import { parseCodeFence } from "@onyx-ai/shared/utils";
import { DilState } from "./interactive/state";
import { MermaidBlock } from "@/lib/answerText/mermaidBlock";
import { readMermaidFenceState } from "@/lib/answerText/remarkMermaidFences";

const DilAnswer = dynamic(
  () => import("./interactive/DilAnswer").then((m) => m.DilAnswer),
  {
    loading: () => (
      <div aria-busy="true" className="h-14 rounded-12 bg-background-tint-01" />
    ),
  }
);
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

/** A fenced code block: the `pre` around one `code`. */
export function AnswerCodeBlock({
  node,
}: React.ComponentProps<"pre"> & ExtraProps) {
  const streaming = useContext(StreamingCodeContext);
  const code = node?.children.find(
    (child): child is Element =>
      child.type === "element" && child.tagName === "code"
  );
  const className = code?.properties.className;
  const languageClass = Array.isArray(className)
    ? className.find(
        (name): name is string =>
          typeof name === "string" && name.startsWith("language-")
      )
    : undefined;
  const { language, fileName } = parseCodeFence(
    languageClass?.slice("language-".length),
    code?.data?.meta ?? undefined
  );
  const source = code ? textOf(code.children).replace(/\n$/, "") : "";
  const interactive = useContext(DilState) && code?.properties.dataInteractive;
  if (interactive === "open" || interactive === "closed") {
    return (
      <DilAnswer
        source={source}
        open={interactive === "open"}
        streaming={streaming}
        offset={node?.position?.start.offset ?? 0}
      />
    );
  }
  const mermaid = readMermaidFenceState(code?.properties.dataMermaid);
  return (
    // not-prose: the answer's typography styles tables, so without it every
    // code line gets a row border, cell padding and the answer's font size.
    // -mx-2: the panel steps out to the chat flow rail on both sides, as the
    // run cards do, so its code stays on the content rail and its buttons on
    // the action rail.
    <div data-testid="answer-code-block" className="not-prose -mx-2">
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
