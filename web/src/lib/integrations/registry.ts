/** Whether a qualified chat tool name is an MCP server's tool. */
export function isMcpToolName(toolName: string): boolean {
  return toolName.startsWith("mcp__");
}

// Mirrors `onyx.db.enums.ActionPolicy` on the backend.
export type ActionPolicy = "ALWAYS" | "ASK" | "DENY";
