import { afterEach, describe, expect, it, mock } from "bun:test";
import { ApiService } from "../src/services/api-service";
import { mockFetch } from "./mocks";

const originalFetch = globalThis.fetch;
afterEach(() => {
  globalThis.fetch = originalFetch;
  mock.restore();
});

function captureHeaders(): Headers[] {
  const seen: Headers[] = [];
  mockFetch(async (_input: RequestInfo | URL, init?: RequestInit) => {
    seen.push(new Headers(init?.headers));
    return Response.json({ chat_session_id: "session" });
  });
  return seen;
}

describe("extra request headers", () => {
  it("sends the provider's headers, read again for each request", async () => {
    const seen = captureHeaders();
    const visitors = ["visitor-1", "visitor-2"];
    const api = new ApiService(
      "https://onyx.test/api",
      () => "key",
      async () => ({ "X-Visitor-Id": visitors.shift()! })
    );
    await api.createChatSession();
    await api.createChatSession();
    expect(seen.map((h) => h.get("X-Visitor-Id"))).toEqual([
      "visitor-1",
      "visitor-2",
    ]);
  });

  it("keeps the widget's own credential and content type", async () => {
    const seen = captureHeaders();
    const api = new ApiService(
      "https://onyx.test/api",
      () => "key",
      () => ({ authorization: "Bearer other", "content-type": "text/plain" })
    );
    await api.createChatSession();
    expect(seen[0].get("Authorization")).toBe("Bearer key");
    expect(seen[0].get("Content-Type")).toBe("application/json");
  });

  it("leaves out headers whose value is not ready", async () => {
    const seen = captureHeaders();
    const api = new ApiService(
      "https://onyx.test/api",
      () => "key",
      () => ({ "X-Visitor-Id": undefined as unknown as string, "X-Empty": "" })
    );
    await api.createChatSession();
    expect(seen[0].has("X-Visitor-Id")).toBe(false);
    expect(seen[0].has("X-Empty")).toBe(false);
  });

  it("sends only its own headers without a provider", async () => {
    const seen = captureHeaders();
    const api = new ApiService("https://onyx.test/api", () => "key");
    await api.createChatSession();
    expect([...seen[0].keys()].sort()).toEqual([
      "authorization",
      "content-type",
    ]);
  });
});
