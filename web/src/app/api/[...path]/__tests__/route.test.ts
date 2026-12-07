/**
 * The dev API proxy forwards request bodies to the backend with Node fetch,
 * which refuses some hop-by-hop request headers that clients such as curl send.
 */
import { NextRequest } from "next/server";

type RouteModule = typeof import("@/app/api/[...path]/route");

const BACKEND = "http://backend.test:8080";
let route: RouteModule;
const savedEnv = { ...process.env };

beforeAll(async () => {
  process.env.INTERNAL_URL = BACKEND;
  process.env.OVERRIDE_API_PRODUCTION = "true";
  route = await import("@/app/api/[...path]/route");
});

afterAll(() => {
  process.env = savedEnv;
});

afterEach(() => {
  jest.restoreAllMocks();
});

function upload(headers: Record<string, string>): NextRequest {
  return new NextRequest("http://localhost:3000/api/plugins/upload/inspect", {
    method: "POST",
    headers: { "content-type": "text/plain", ...headers },
    body: "bundle bytes",
    duplex: "half",
  });
}

describe("API proxy route", () => {
  it.each([
    ["expect", "100-continue"],
    ["transfer-encoding", "chunked"],
    ["keep-alive", "timeout=5"],
    ["upgrade", "h2c"],
  ])(
    "forwards a request that has a %s header",
    async (name: string, value: string) => {
      const fetchSpy = jest.spyOn(global, "fetch").mockResolvedValue(
        new Response(JSON.stringify({ ok: true }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        })
      );

      const response = await route.POST(upload({ [name]: value }), {
        params: Promise.resolve({ path: ["skills", "plugins", "inspect"] }),
      });

      expect(response.status).toBe(200);
      expect(await response.json()).toEqual({ ok: true });
      expect(fetchSpy).toHaveBeenCalledTimes(1);
      const [url, init] = fetchSpy.mock.calls[0]!;
      // Node's Request applies fetch's checks, e.g. a streamed body needs duplex.
      const forwarded = new Request(url, init);
      expect(forwarded.url).toBe(`${BACKEND}/skills/plugins/inspect`);
      expect(forwarded.headers.has(name)).toBe(false);
      expect(forwarded.headers.get("content-type")).toBe("text/plain");
      expect(await forwarded.text()).toBe("bundle bytes");
    }
  );
});
