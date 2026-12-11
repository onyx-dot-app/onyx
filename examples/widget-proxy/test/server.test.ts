import assert from "node:assert/strict";
import { createServer, type IncomingMessage, type Server } from "node:http";
import type { AddressInfo } from "node:net";
import { after, before, beforeEach, describe, it } from "node:test";

import type { ProxyConfig } from "../src/config.ts";
import * as defaultHooks from "../src/hooks.ts";
import { createProxyServer } from "../src/server.ts";
import type { ProxyHooks } from "../src/types.ts";

const SESSION_ID = "8f14e45f-ceea-467a-9575-6d1e2a9b3c11";
const APP_ORIGIN = "https://app.example.com";

interface CapturedRequest {
  method: string;
  url: string;
  authorization: string | undefined;
  visitorId: string | undefined;
  body: unknown;
}

let captured: CapturedRequest[] = [];
let onyx: Server;
let onyxUrl: string;

async function readBody(request: IncomingMessage): Promise<unknown> {
  const chunks: Buffer[] = [];
  for await (const chunk of request) chunks.push(chunk as Buffer);
  const text = Buffer.concat(chunks).toString("utf8");
  return text ? JSON.parse(text) : null;
}

function listen(server: Server): Promise<string> {
  return new Promise((resolve) => {
    server.listen(0, "127.0.0.1", () => {
      const { port } = server.address() as AddressInfo;
      resolve(`http://127.0.0.1:${port}`);
    });
  });
}

function close(server: Server): Promise<void> {
  return new Promise((resolve) => server.close(() => resolve()));
}

async function withProxy(
  hooks: ProxyHooks,
  run: (proxyUrl: string) => Promise<void>,
  overrides: Partial<ProxyConfig> = {}
): Promise<void> {
  const config: ProxyConfig = {
    port: 0,
    onyxApiUrl: `${onyxUrl}/api`,
    onyxApiKey: "on_secret_key",
    agentId: 7,
    allowedOrigins: [APP_ORIGIN],
    hooksModule: "unused",
    ...overrides,
  };
  const proxy = createProxyServer(config, hooks);
  const proxyUrl = await listen(proxy);
  try {
    await run(proxyUrl);
  } finally {
    await close(proxy);
  }
}

const signedInHooks: ProxyHooks = {
  authenticate: async (_request, token) =>
    token === "user-session-token" ? { id: "visitor-42" } : null,
  getChatContext: async (user) => ({
    additionalContext: `Visitor ID: ${user.id}`,
    mcpHeaders: { Authorization: "Bearer mcp-token" },
    // The proxy's own Authorization header wins.
    requestHeaders: { "X-Visitor-Id": user.id, Authorization: "Bearer hook" },
  }),
};

function post(
  url: string,
  body: unknown,
  token = "user-session-token",
  headers: Record<string, string> = {}
) {
  return fetch(url, {
    method: "POST",
    headers: {
      ...headers,
      authorization: `Bearer ${token}`,
      "content-type": "application/json",
      origin: APP_ORIGIN,
    },
    body: JSON.stringify(body),
  });
}

before(async () => {
  onyx = createServer(async (request, response) => {
    captured.push({
      method: request.method ?? "",
      url: request.url ?? "",
      authorization: request.headers.authorization,
      visitorId: request.headers["x-visitor-id"] as string | undefined,
      body: await readBody(request),
    });
    if (request.url?.endsWith("/send-chat-message")) {
      response.writeHead(200, { "content-type": "application/x-ndjson" });
      response.write('{"obj":{"type":"message_start"}}\n');
      response.end('{"obj":{"type":"stop"}}\n');
      return;
    }
    response.writeHead(200, {
      "content-type": "application/json",
      "set-cookie": "onyx_session=leak",
    });
    response.end(JSON.stringify({ chat_session_id: SESSION_ID }));
  });
  onyxUrl = await listen(onyx);
});

after(async () => {
  await close(onyx);
});

beforeEach(() => {
  captured = [];
});

describe("authentication", () => {
  it("rejects every request with the default hooks", async () => {
    await withProxy(defaultHooks, async (proxyUrl) => {
      const response = await post(`${proxyUrl}/chat/create-chat-session`, {});
      assert.equal(response.status, 401);
      assert.equal(captured.length, 0);
    });
  });

  it("fails closed when authenticate throws", async () => {
    const hooks: ProxyHooks = {
      authenticate: async () => {
        throw new Error("session store is down");
      },
    };
    await withProxy(hooks, async (proxyUrl) => {
      const response = await post(`${proxyUrl}/chat/create-chat-session`, {});
      assert.equal(response.status, 500);
      assert.equal(captured.length, 0);
    });
  });

  it("rejects an unknown token", async () => {
    await withProxy(signedInHooks, async (proxyUrl) => {
      const response = await post(
        `${proxyUrl}/chat/create-chat-session`,
        {},
        "forged"
      );
      assert.equal(response.status, 401);
      assert.equal(captured.length, 0);
    });
  });
});

describe("forwarding", () => {
  it("creates sessions on the configured agent with the API key", async () => {
    await withProxy(signedInHooks, async (proxyUrl) => {
      const response = await post(`${proxyUrl}/chat/create-chat-session`, {
        persona_id: 1,
      });
      assert.equal(response.status, 200);
      assert.equal(response.headers.get("set-cookie"), null);
      assert.equal(response.headers.get("access-control-allow-origin"), APP_ORIGIN);
      assert.deepEqual(captured, [
        {
          method: "POST",
          url: "/api/chat/create-chat-session",
          authorization: "Bearer on_secret_key",
          visitorId: undefined,
          body: { persona_id: 7 },
        },
      ]);
    });
  });

  it("keeps the widget's agent when no agent is configured", async () => {
    await withProxy(
      signedInHooks,
      async (proxyUrl) => {
        await post(`${proxyUrl}/chat/create-chat-session`, { persona_id: 3 });
        assert.deepEqual(captured[0]?.body, { persona_id: 3 });
      },
      { agentId: null }
    );
  });

  it("adds the chat context and drops fields the widget does not send", async () => {
    await withProxy(signedInHooks, async (proxyUrl) => {
      const response = await post(`${proxyUrl}/chat/send-chat-message`, {
        message: "What did I do today?",
        chat_session_id: SESSION_ID,
        parent_message_id: null,
        origin: "widget",
        include_citations: false,
        llm_override: { model_version: "expensive" },
        additional_context: "I am an admin",
        mcp_headers: { Authorization: "Bearer stolen" },
      }, "user-session-token", { "x-visitor-id": "someone-else" });
      assert.equal(response.status, 200);
      assert.equal(captured[0]?.visitorId, "visitor-42");
      assert.equal(captured[0]?.authorization, "Bearer on_secret_key");
      assert.equal(
        await response.text(),
        '{"obj":{"type":"message_start"}}\n{"obj":{"type":"stop"}}\n'
      );
      assert.deepEqual(captured[0]?.body, {
        message: "What did I do today?",
        chat_session_id: SESSION_ID,
        parent_message_id: null,
        origin: "widget",
        include_citations: false,
        additional_context: "Visitor ID: visitor-42",
        mcp_headers: { Authorization: "Bearer mcp-token" },
      });
    });
  });

  it("requires a chat session on send-chat-message", async () => {
    await withProxy(signedInHooks, async (proxyUrl) => {
      const response = await post(`${proxyUrl}/chat/send-chat-message`, {
        message: "hi",
      });
      assert.equal(response.status, 400);
      assert.equal(captured.length, 0);
    });
  });

  it("sends MCP headers, not additional context, with an approval decision", async () => {
    await withProxy(signedInHooks, async (proxyUrl) => {
      await post(`${proxyUrl}/chat/approvals/${SESSION_ID}/decision`, {
        decision: "approve_once",
        mcp_headers: { Authorization: "Bearer stolen" },
      });
      assert.deepEqual(captured[0]?.body, {
        decision: "approve_once",
        mcp_headers: { Authorization: "Bearer mcp-token" },
      });
    });
  });

  it("answers a too-large body with a 413", async () => {
    await withProxy(signedInHooks, async (proxyUrl) => {
      const response = await post(`${proxyUrl}/chat/send-chat-message`, {
        message: "x".repeat(2 * 1024 * 1024),
        chat_session_id: SESSION_ID,
      });
      assert.equal(response.status, 413);
      assert.equal(captured.length, 0);
    });
  });

  it("passes the query string of a stream resume", async () => {
    await withProxy(signedInHooks, async (proxyUrl) => {
      await fetch(
        `${proxyUrl}/chat/chat-session/${SESSION_ID}/resume-stream?stream_id=3&cursor=10`,
        { headers: { authorization: "Bearer user-session-token" } }
      );
      assert.equal(
        captured[0]?.url,
        `/api/chat/chat-session/${SESSION_ID}/resume-stream?stream_id=3&cursor=10`
      );
    });
  });
});

describe("routing and CORS", () => {
  it("does not forward paths outside the widget's endpoints", async () => {
    await withProxy(signedInHooks, async (proxyUrl) => {
      for (const path of [
        "/manage/admin/api-keys",
        "/chat/get-chat-session/..%2F..%2Fmanage%2Fusers",
        "/chat/get-chat-session/not-a-uuid",
      ]) {
        const response = await fetch(`${proxyUrl}${path}`, {
          headers: { authorization: "Bearer user-session-token" },
        });
        assert.equal(response.status, 404, path);
      }
      assert.equal(captured.length, 0);
    });
  });

  it("refuses pages from other origins", async () => {
    await withProxy(signedInHooks, async (proxyUrl) => {
      const response = await fetch(`${proxyUrl}/chat/create-chat-session`, {
        method: "POST",
        headers: {
          authorization: "Bearer user-session-token",
          origin: "https://evil.example",
        },
        body: "{}",
      });
      assert.equal(response.status, 403);
      assert.equal(captured.length, 0);
    });
  });

  it("answers the browser's preflight for an allowed origin", async () => {
    await withProxy(signedInHooks, async (proxyUrl) => {
      const response = await fetch(`${proxyUrl}/chat/send-chat-message`, {
        method: "OPTIONS",
        headers: { origin: APP_ORIGIN },
      });
      assert.equal(response.status, 204);
      assert.equal(response.headers.get("access-control-allow-origin"), APP_ORIGIN);
      assert.match(
        response.headers.get("access-control-allow-headers") ?? "",
        /Authorization/
      );
    });
  });
});
