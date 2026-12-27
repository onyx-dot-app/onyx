import { JSX } from "react";

/**
 * Utility functions to handle thinking tokens in AI messages
 */

/**
 * Check if a message contains partial thinking tokens (streaming)
 */
export function hasPartialThinkingTokens(
  content: string | JSX.Element
): boolean {
  if (typeof content !== "string") return false;

  const thinkOpenCount = (content.match(/<think>/g) || []).length;
  const thinkCloseCount = (content.match(/<\/think>/g) || []).length;
  const thinkingOpenCount = (content.match(/<thinking>/g) || []).length;
  const thinkingCloseCount = (content.match(/<\/thinking>/g) || []).length;

  return (
    thinkOpenCount > thinkCloseCount || thinkingOpenCount > thinkingCloseCount
  );
}

/**
 * Remove thinking tokens from content
 */
export function removeThinkingTokens(content: string): string {
  // First, remove complete thinking blocks
  let result = content.replace(/<think>[\s\S]*?<\/think>/g, "");
  result = result.replace(/<thinking>[\s\S]*?<\/thinking>/g, "");

  if (hasPartialThinkingTokens(result)) {
    const lastThinkPos = result.lastIndexOf("<think>");
    const lastThinkingPos = result.lastIndexOf("<thinking>");

    const startPos = Math.max(lastThinkPos, lastThinkingPos);

    if (startPos >= 0) {
      // Only keep content before the last opening tag
      result = result.substring(0, startPos);
    }
  }

  return result;
}
