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

  it("asks the backend for an answer without compression", async () => {
    const fetchSpy = jest
      .spyOn(global, "fetch")
      .mockResolvedValue(new Response("{}", { status: 200 }));

    await route.POST(upload({ "accept-encoding": "gzip, br" }), {
      params: Promise.resolve({ path: ["me"] }),
    });

    const [url, init] = fetchSpy.mock.calls[0]!;
    expect(new Request(url, init).headers.get("accept-encoding")).toBe(
      "identity"
    );
  });
});

describe("development fixture routing", () => {
  const marketplace = "00000000-0000-0000-0000-000019861001";

  beforeEach(() => {
    jest.replaceProperty(process, "env", {
      ...process.env,
      NODE_ENV: "development",
    });
  });

  it.each([marketplace, "9860000100", "dev-file-4"])(
    "forwards browser downloads named %s",
    async (filename) => {
      const path = [
        "chat",
        "sessions",
        "real",
        "browser",
        "downloads",
        filename,
      ];
      const fetchSpy = jest
        .spyOn(global, "fetch")
        .mockResolvedValue(new Response("attachment"));
      const response = await route.GET(
        new NextRequest("http://localhost:3000/api/" + path.join("/")),
        { params: Promise.resolve({ path }) }
      );
      expect(fetchSpy).toHaveBeenCalledTimes(1);
      expect(await response.text()).toBe("attachment");
    }
  );

  it.each([
    `marketplaces/${marketplace}/sync`,
    `plugins/${marketplace}/enabled`,
    "chat/delete-chat-session/dev-chat-1",
    "user/projects/file/dev-file-4",
    "scheduled-tasks/dev-task-1/run-now",
    "integrations/9860000010/configuration",
    "persona/9860000020/share",
  ])("keeps writes to %s local", async (endpoint) => {
    const fetchSpy = jest
      .spyOn(global, "fetch")
      .mockResolvedValue(new Response());
    const response = await route.POST(
      new NextRequest("http://localhost:3000/api/" + endpoint, {
        method: "POST",
      }),
      { params: Promise.resolve({ path: endpoint.split("/") }) }
    );
    expect(fetchSpy).not.toHaveBeenCalled();
    expect(response.status).toBe(409);
  });
});
