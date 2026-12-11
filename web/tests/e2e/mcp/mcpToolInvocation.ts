import { createHash } from "crypto";
import { type Page, expect } from "@playwright/test";
import type { IntegrationAction } from "@/lib/integrations/types";
import {
  getToolPacketCounts,
  sendMessageAndCaptureStreamPackets,
} from "@tests/e2e/utils/chatStream";
import {
  addMockLlmConversation,
  mockLlmNonce,
  mockLlmToolCallReply,
} from "@tests/e2e/utils/mockLlm";

const sanitize = (name: string): string => name.replace(/[^a-zA-Z0-9_-]/g, "_");

/** The name the LLM sees for an MCP tool; it matches `model_tool_name` in
 * the backend. The namespace is the name of the MCP server: the name that the
 * server gives itself when it answers at create, else the integration's name
 * (as for a server that needs a sign-in first). A server name too long to
 * leave 24 characters for the tool name becomes its start and a short hash of
 * it; then the tool name is cut to fit. */
export function qualifiedMcpToolName(
  serverName: string,
  toolName: string
): string {
  const maxLength = 64;
  const hashLength = 8;
  const minToolLength = 24;
  let namespace = sanitize(serverName);
  if (`mcp__${namespace}__`.length + minToolLength > maxLength) {
    const digest = createHash("sha256")
      .update(serverName)
      .digest("hex")
      .slice(0, hashLength);
    const start = maxLength - "mcp_____".length - hashLength - minToolLength;
    namespace = `${namespace.slice(0, start)}_${digest}`;
  }
  const prefix = `mcp__${namespace}__`;
  return prefix + sanitize(toolName).slice(0, maxLength - prefix.length);
}

/** An MCP tool in the action list of an integration (with one MCP server).
 * Admin policies and agent settings name it by its id. */
export function mcpToolAction(
  actions: IntegrationAction[],
  toolName: string
): IntegrationAction {
  const action = actions.find(
    ({ key, mcp_server_id }) => mcp_server_id != null && key === toolName
  );
  if (!action) {
    throw new Error(
      `Missing MCP tool ${toolName}. Saw: ${actions
        .map(({ key }) => key)
        .join(", ")}`
    );
  }
  return action;
}

/** The action of an MCP tool. Its key is the reference
 * `<mcp_server_id>:<tool>`. */
export function mcpToolAction<T extends { key: string }>(
  actions: T[],
  toolName: string
): T {
  const action = actions.find((candidate) =>
    candidate.key.endsWith(`:${toolName}`)
  );
  if (!action) {
    throw new Error(
      `Missing ${toolName}. Saw: ${actions.map((a) => a.key).join(", ")}`
    );
  }
  return action;
}

/**
 * Send a chat message and return the tool's invocation packet counts. The mock LLM
 * calls the tool only when the request offers it.
 */
export async function sendMcpToolCall(
  page: Page,
  toolName: string
): Promise<{ start: number; delta: number; debug: number }> {
  const nonce = mockLlmNonce();
  const callId = `call-${nonce}`;
  await addMockLlmConversation({
    name: `mcp-${nonce}`,
    conditions: { prompt_contains: [nonce] },
    replies: [
      mockLlmToolCallReply([
        { id: callId, name: toolName, arguments: { name: nonce } },
      ]),
      { text: "Done.", conditions: { has_results_for: [callId] } },
    ],
  });

  const prompt = [
    `Call the MCP tool "${toolName}" now.`,
    `Pass {"name":"${nonce}"} as the arguments.`,
    "Return the exact tool output.",
  ].join(" ");

  const packets = await sendMessageAndCaptureStreamPackets(page, prompt, {
    waitForAiMessage: false,
  });

  return getToolPacketCounts(packets, toolName);
}

/** Assert the tool ran (start / delta / debug packets were all emitted). */
export async function expectMcpToolInvoked(
  page: Page,
  toolName: string
): Promise<void> {
  const counts = await sendMcpToolCall(page, toolName);
  expect(counts.start).toBeGreaterThan(0);
  expect(counts.delta).toBeGreaterThan(0);
  expect(counts.debug).toBeGreaterThan(0);
}

/** Assert the tool did NOT run because its integration is off in this chat. */
export async function expectMcpToolNotInvoked(
  page: Page,
  toolName: string,
  excludedIntegrationId: number
): Promise<void> {
  const requestPromise = page.waitForRequest(
    (request) =>
      request.method() === "POST" &&
      new URL(request.url()).pathname === "/api/chat/send-chat-message"
  );
  const counts = await sendMcpToolCall(page, toolName);
  const body = (await requestPromise).postDataJSON();
  expect(body.tool_options.allowed).toEqual(
    expect.not.arrayContaining([
      expect.objectContaining({
        type: "integration",
        integration_id: excludedIntegrationId,
      }),
    ])
  );
  expect(counts.start).toBe(0);
  expect(counts.delta).toBe(0);
  expect(counts.debug).toBe(0);
}
