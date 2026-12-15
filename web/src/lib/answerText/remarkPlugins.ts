import type { PluggableList } from "unified";
import remarkGfm from "remark-gfm";
import remarkMath from "remark-math";
import { remarkDetails } from "@/lib/answerText/remarkDetails";
import { remarkGithubAlerts } from "@/lib/answerText/remarkGithubAlerts";
import { remarkMermaidFences } from "@/lib/answerText/remarkMermaidFences";

/**
 * The remark plugins of every markdown view that renders code blocks with
 * `AnswerCodeBlock`: GFM, math and Mermaid fences. Math is `$$…$$`, and
 * also `$…$` with `singleDollarTextMath`. A list never names a plugin
 * twice (unified would merge the second options into the first object): a
 * view that needs other math options builds its own list here.
 */
export function markdownRemarkPlugins({
  singleDollarTextMath,
}: {
  singleDollarTextMath: boolean;
}): PluggableList {
  return [
    remarkGfm,
    [remarkMath, { singleDollarTextMath }],
    remarkMermaidFences,
  ];
}

/** `markdownRemarkPlugins` with `$$…$$` math only. */
export const MARKDOWN_REMARK_PLUGINS = markdownRemarkPlugins({
  singleDollarTextMath: false,
});

/**
 * The remark plugins of answer markdown, shared by `AnswerMarkdown` and find
 * in chat, so both read each fence the same way. Math is `$$…$$` only (see
 * `prepareAnswerMarkdown`).
 */
export const ANSWER_REMARK_PLUGINS: PluggableList = [
  ...MARKDOWN_REMARK_PLUGINS,
  remarkGithubAlerts,
  remarkDetails,
];

/** For the last block of a streaming answer: hides a tag still arriving. */
export const STREAMING_ANSWER_REMARK_PLUGINS: PluggableList = [
  ...ANSWER_REMARK_PLUGINS.slice(0, -1),
  [remarkDetails, { streaming: true }],
];
