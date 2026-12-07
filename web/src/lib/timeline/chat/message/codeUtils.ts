import React from "react";

export function extractTextFromReactNode(node: React.ReactNode): string {
  if (typeof node === "string") return node;
  if (typeof node === "number") return String(node);
  if (!node) return "";

  if (React.isValidElement<{ children?: React.ReactNode }>(node)) {
    return extractTextFromReactNode(node.props.children);
  }

  if (Array.isArray(node)) {
    return node.map(extractTextFromReactNode).join("");
  }

  return "";
}

const QUOTE_MARKER_REGEX = /^ {0,3}> ?/;
const LIST_MARKER_REGEX = /^[ \t]*(?:[-*+]|\d{1,9}[.)])(?:[ \t]+|$)/;
const FENCE_REGEX = /^([ \t]*)(`{3,}|~{3,})(.*)$/;

const stripQuotes = (
  line: string,
  maxDepth: number = Infinity
): { depth: number; rest: string } => {
  let depth = 0;
  let rest = line;
  while (depth < maxDepth) {
    const match = QUOTE_MARKER_REGEX.exec(rest);
    if (!match) break;
    rest = rest.slice(match[0].length);
    depth++;
  }
  return { depth, rest };
};

const widthOf = (text: string): number => {
  let column = 0;
  for (const char of text) {
    column = char === "\t" ? column + 4 - (column % 4) : column + 1;
  }
  return column;
};

const indentOf = (text: string): number =>
  widthOf(/^[ \t]*/.exec(text)?.[0] ?? "");

type FenceRole = "open" | "close" | "code" | "text";

interface OpenFence {
  fence: string;
  quoteDepth: number;
  base: number;
}

const classifyFenceLines = (lines: string[]): FenceRole[] => {
  let open: OpenFence | null = null;
  let listColumn = 0;

  const containerEnded = (fence: OpenFence, line: string): boolean => {
    const { depth, rest } = stripQuotes(line, fence.quoteDepth);
    if (rest.trim() === "") return depth < fence.quoteDepth;
    return depth < fence.quoteDepth || indentOf(rest) < fence.base;
  };

  return lines.map((line): FenceRole => {
    if (open !== null) {
      if (!containerEnded(open, line)) {
        const { rest } = stripQuotes(line, open.quoteDepth);
        const match = FENCE_REGEX.exec(rest);
        const fence = match?.[2] ?? "";
        if (
          match &&
          indentOf(rest) <= open.base + 3 &&
          fence[0] === open.fence[0] &&
          fence.length >= open.fence.length &&
          (match[3] ?? "").trim() === ""
        ) {
          open = null;
          return "close";
        }
        return "code";
      }
      open = null;
    }

    const { depth, rest } = stripQuotes(line);
    if (rest.trim() === "") return "text";
    const marker = LIST_MARKER_REGEX.exec(rest);
    const fenceStart = marker ? marker[0].length : 0;
    if (marker) {
      listColumn = widthOf(marker[0]);
    } else if (indentOf(rest) < listColumn) {
      listColumn = 0;
    }
    const match = FENCE_REGEX.exec(rest.slice(fenceStart));
    if (!match) return "text";
    const indentText = match[1] ?? "";
    const indent = widthOf(indentText);
    if (marker ? indent > 0 : indent > listColumn + 3) return "text";
    const fence = match[2] ?? "";
    const info = match[3] ?? "";
    // Backtick fences cannot have backticks in the info string.
    if (fence.startsWith("`") && info.includes("`")) return "text";
    open = { fence, quoteDepth: depth, base: listColumn };
    return "open";
  });
};

export const replaceFencedCodeBlocks = (
  content: string,
  replace: (block: string) => string
): string => {
  const lines = content.split("\n");
  const classified = classifyFenceLines(lines);
  const out: string[] = [];
  let block: string[] | null = null;
  for (const [i, line] of lines.entries()) {
    const role = classified[i];
    if (block && (role === "code" || role === "close")) {
      block.push(line);
      if (role === "close") {
        out.push(replace(block.join("\n")));
        block = null;
      }
      continue;
    }
    if (block) {
      out.push(replace(block.join("\n")));
      block = null;
    }
    if (role === "open") {
      block = [line];
    } else {
      out.push(line);
    }
  }
  if (block) out.push(replace(block.join("\n")));
  return out.join("\n");
};

// We must preprocess LaTeX in the LLM output to avoid improper formatting

export const preprocessLaTeX = (content: string) => {
  const codeBlockRegex = /^```[\s\S]*?```$/;
  const isCodeBlock = codeBlockRegex.test(content.trim());

  if (isCodeBlock) {
    return content;
  }

  const codeBlocks: string[] = [];
  const withCodeBlocksReplaced = replaceFencedCodeBlocks(content, (block) => {
    const placeholder = `___CODE_BLOCK_${codeBlocks.length}___`;
    codeBlocks.push(block);
    return placeholder;
  });

  const codeProtected = withCodeBlocksReplaced.replace(
    /\b(\w+(?:\s*-\w+)*\s*(?:'[^']*')?)\s*\{[^}]*?\$\d+[^}]*?\}/g,
    (match) => {
      return match.replace(/\$/g, "___DOLLAR_PLACEHOLDER___");
    }
  );

  const shellProtected = codeProtected.replace(
    /\b(?:print|echo|awk|sed|grep)\s+.*?\$\d+/g,
    (match) => match.replace(/\$/g, "___DOLLAR_PLACEHOLDER___")
  );

  const inlineCodeProtected = shellProtected.replace(/`[^`]+`/g, (match) => {
    return match.replace(/\$/g, "___DOLLAR_PLACEHOLDER___");
  });

  const processedForLatex = inlineCodeProtected.replace(
    /\$([^\s$][^$]*?[^\s$])\$/g,
    (_, equation) => `$${equation}$`
  );

  const currencyEscaped = processedForLatex.replace(
    /\$(\d+(?:\.\d*)?)/g,
    (_, p1) => `\\$${p1}`
  );

  const blockProcessed = currencyEscaped.replace(
    /\\\[([\s\S]*?)\\\]/g,
    (_, equation) => `$$${equation}$$`
  );

  const inlineProcessed = blockProcessed.replace(
    /\\\(([\s\S]*?)\\\)/g,
    (_, equation) => `$$${equation}$$`
  );

  const restoredDollars = inlineProcessed.replace(
    /___DOLLAR_PLACEHOLDER___/g,
    "$"
  );

  const restoredCodeBlocks = restoredDollars.replace(
    /___CODE_BLOCK_(\d+)___/g,
    (_, index) => codeBlocks[parseInt(index)] ?? ""
  );

  return restoredCodeBlocks;
};

const protectCodeFences = (
  content: string,
  label: string
): {
  head: string;
  tail: string;
  restore: (s: string) => string;
} => {
  const nonce = Math.random().toString(36).slice(2);
  const blocks: string[] = [];
  const replaced = content.replace(/```[\s\S]*?```/g, (match) => {
    blocks.push(match);
    return `___${label}_${nonce}_CB_${blocks.length - 1}___`;
  });

  const lastOpen = replaced.lastIndexOf("```");
  const head = lastOpen >= 0 ? replaced.slice(0, lastOpen) : replaced;
  const tail = lastOpen >= 0 ? replaced.slice(lastOpen) : "";

  return {
    head,
    tail,
    restore: (s) =>
      s.replace(
        new RegExp(`___${label}_${nonce}_CB_(\\d+)___`, "g"),
        (_, i) => blocks[Number(i)] ?? ""
      ),
  };
};

export const escapeIncompleteBlockMath = (content: string): string => {
  const { head, tail, restore } = protectCodeFences(content, "MATHESC");

  const parts = head.split("$$");
  let processedHead = head;
  if (parts.length % 2 === 0) {
    const last = parts[parts.length - 1] ?? "";
    const before = parts.slice(0, -1).join("$$");
    processedHead = `${before}\\$\\$${last}`;
  }

  return restore(processedHead + tail);
};

export const escapeIncompleteInlineMath = (content: string): string => {
  const {
    head: rawHead,
    tail,
    restore: restoreFences,
  } = protectCodeFences(content, "INLMATH");

  const blockMath: string[] = [];
  const blockNonce = Math.random().toString(36).slice(2);
  let working = rawHead.replace(/\$\$[\s\S]*?\$\$/g, (match) => {
    blockMath.push(match);
    return `___INLMATH_${blockNonce}_BM_${blockMath.length - 1}___`;
  });

  const indices: number[] = [];
  for (let i = 0; i < working.length; i++) {
    if (working[i] === "$" && (i === 0 || working[i - 1] !== "\\")) {
      indices.push(i);
    }
  }
  if (indices.length % 2 === 1) {
    const last = indices[indices.length - 1] as number;
    working = working.slice(0, last) + "\\$" + working.slice(last + 1);
  }

  const restoredBlocks = working.replace(
    new RegExp(`___INLMATH_${blockNonce}_BM_(\\d+)___`, "g"),
    (_, i) => blockMath[Number(i)] ?? ""
  );
  return restoreFences(restoredBlocks + tail);
};
