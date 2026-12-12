import { test, expect } from "@tests/e2e/fixtures/base";
import { qualifiedMcpToolName } from "@tests/e2e/mcp/mcpToolInvocation";

// The backend's test_mcp_tool_schema.py pins the same case.
test("a long MCP server name gives the backend's tool name", () => {
  const server = "Health pw-" + "0123456789abcdef".repeat(3);
  expect(qualifiedMcpToolName(server, "check_service_health")).toBe(
    "mcp__Health_pw-0123456789abcd_aff9e499__check_service_health"
  );
  expect(qualifiedMcpToolName(server, "t".repeat(80))).toHaveLength(64);
  expect(qualifiedMcpToolName("Gmail", "search")).toBe("mcp__Gmail__search");
});
