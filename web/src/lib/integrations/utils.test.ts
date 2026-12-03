import {
  isMcpToolName,
  toolNameIntegrationId,
} from "@/lib/integrations/registry";
import { parsePositiveId } from "@/lib/integrations/utils";

describe("route ID boundary", () => {
  test.each(["7", "0007", String(Number.MAX_SAFE_INTEGER)])(
    "accepts positive safe integer %s",
    (value) => {
      expect(parsePositiveId(value)).toBe(Number(value));
    }
  );

  test.each([
    undefined,
    "",
    "0",
    "-7",
    "7.1",
    "7abc",
    "1e2",
    "0x7",
    "Infinity",
    "NaN",
    " 7",
    "9007199254740992",
  ])("rejects an invalid ID %s", (value) => {
    expect(parsePositiveId(value)).toBeNull();
  });
});

test("a qualified tool name gives its integration", () => {
  expect(toolNameIntegrationId("mcp__18__Acme_Tracker__get_me")).toBe(18);
  expect(toolNameIntegrationId("custom__4__list_reports")).toBe(4);
  expect(toolNameIntegrationId("app__7__github_user_read")).toBe(7);
  expect(toolNameIntegrationId("get_me")).toBeNull();
  expect(toolNameIntegrationId("mcp__x__get_me")).toBeNull();
});

test("only an MCP server's tool has an MCP tool name", () => {
  expect(isMcpToolName("mcp__18__Acme_Tracker__get_me")).toBe(true);
  expect(isMcpToolName("custom__4__list_reports")).toBe(false);
});
