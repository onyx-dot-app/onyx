/** The proxy sends artifact links where the link page would send them, with a
 * real HTTP redirect: the Library file page when the user can read the file
 * there, else the owning chat or its shared view. */
import { NextRequest } from "next/server";
import { proxy } from "@/proxy";

const APP_DOMAIN = "https://onyx.example.com";
const ARTIFACT_ID = "3f2b8c1e-4d5a-4b6c-8d7e-9f0a1b2c3d4e";

jest.mock("server-only", () => ({}), { virtual: true });

jest.mock("next/headers", () => ({
  headers: jest.fn(),
  cookies: jest.fn(),
}));

const fetchMock = jest.fn<
  Promise<Response>,
  [RequestInfo | URL, RequestInit?]
>();

beforeAll(() => {
  global.fetch = fetchMock;
});

beforeEach(() => {
  fetchMock.mockReset();
});

function json(body: object, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

interface BackendState {
  /** The metadata route's `library`: set only for the file's owner. */
  libraryReadable?: boolean;
  access?: "owner" | "chat_reader" | "file_only";
  artifactStatus?: number;
}

function backend({
  libraryReadable = true,
  access = "chat_reader",
  artifactStatus = 200,
}: BackendState): void {
  fetchMock.mockImplementation(async (input) => {
    const url = String(input);
    if (url.includes(`/chat/artifacts/${ARTIFACT_ID}`)) {
      if (artifactStatus !== 200) return json({}, artifactStatus);
      return json({
        access,
        chat_id: "c1",
        library: libraryReadable ? { id: ARTIFACT_ID } : null,
      });
    }
    throw new Error(`unexpected fetch ${url}`);
  });
}

function request(path: string): NextRequest {
  return new NextRequest(`${APP_DOMAIN}${path}`, {
    headers: { cookie: "session=abc" },
  });
}

function fetchedUrls(): string[] {
  return fetchMock.mock.calls.map(([url]) => String(url));
}

describe("artifact link redirect", () => {
  test("redirects a version link to the file page", async () => {
    backend({});

    const res = await proxy(request(`/app/artifacts/${ARTIFACT_ID}/v2`));

    expect(res.status).toBe(307);
    expect(res.headers.get("location")).toBe(
      `${APP_DOMAIN}/app/library/files/${ARTIFACT_ID}?version=2`
    );
    expect(fetchedUrls()).toEqual(
      expect.arrayContaining([
        expect.stringMatching(
          new RegExp(`/chat/artifacts/${ARTIFACT_ID}\\?version=2$`)
        ),
      ])
    );
    for (const [, init] of fetchMock.mock.calls) {
      expect(new Headers(init?.headers).get("cookie")).toContain("session=abc");
    }
  });

  test("redirects a link with no version to the newest version", async () => {
    backend({});

    const res = await proxy(request(`/app/artifacts/${ARTIFACT_ID}`));

    expect(res.headers.get("location")).toBe(
      `${APP_DOMAIN}/app/library/files/${ARTIFACT_ID}`
    );
  });

  test("redirects a chat reader who does not own the file to the shared chat", async () => {
    backend({ libraryReadable: false });

    const res = await proxy(request(`/app/artifacts/${ARTIFACT_ID}/v2`));

    expect(res.status).toBe(307);
    expect(res.headers.get("location")).toBe(
      `${APP_DOMAIN}/app?sharedChatId=c1&artifactId=${ARTIFACT_ID}&artifactVersion=2`
    );
  });

  test("redirects the chat's owner to the chat", async () => {
    backend({ libraryReadable: false, access: "owner" });

    const res = await proxy(request(`/app/artifacts/${ARTIFACT_ID}`));

    expect(res.headers.get("location")).toBe(
      `${APP_DOMAIN}/app?chatId=c1&artifactId=${ARTIFACT_ID}`
    );
  });

  test("passes through a viewer who may open only the file", async () => {
    backend({ libraryReadable: false, access: "file_only" });

    const res = await proxy(request(`/app/artifacts/${ARTIFACT_ID}/v2`));

    expect(res.headers.get("location")).toBeNull();
    expect(res.headers.get("x-middleware-next")).toBe("1");
  });

  test("passes through when the artifact is not readable, with no Library read", async () => {
    backend({ artifactStatus: 404 });

    const res = await proxy(request(`/app/artifacts/${ARTIFACT_ID}/v2`));

    expect(res.headers.get("location")).toBeNull();
    expect(fetchedUrls().some((url) => url.includes("/library/files/"))).toBe(
      false
    );
  });

  test("does not ask the Library route for a chat reader", async () => {
    backend({ libraryReadable: false });

    await proxy(request(`/app/artifacts/${ARTIFACT_ID}`));

    expect(fetchedUrls().some((url) => url.includes("/library/files/"))).toBe(
      false
    );
  });

  test("sends a version the file page cannot open to the chat", async () => {
    backend({});

    const res = await proxy(request(`/app/artifacts/${ARTIFACT_ID}/v0`));

    expect(res.headers.get("location")).toBe(
      `${APP_DOMAIN}/app?sharedChatId=c1&artifactId=${ARTIFACT_ID}&artifactVersion=0`
    );
  });

  test("does not call the backend for other paths or bad links", async () => {
    backend({});

    await proxy(request("/app/library"));
    await proxy(request("/app/artifacts/not-an-id/v2"));

    expect(fetchMock).not.toHaveBeenCalled();
  });
});
