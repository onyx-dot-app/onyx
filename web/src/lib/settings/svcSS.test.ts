import {
  fetchAuthPageFallbackSS,
  fetchEnterpriseSettingsSS,
} from "@/lib/settings/svcSS";
import { SWR_KEYS } from "@/lib/swr-keys";
import { ORIGINAL_PATH_HEADER } from "@/lib/auth/paths";

const mockHeaders = jest.fn<Promise<Headers>, []>();
jest.mock("next/headers", () => ({
  cookies: async () => ({ getAll: () => [] }),
  headers: () => mockHeaders(),
}));

const ENTERPRISE = { application_name: "Acme" };
const fetchMock = jest.spyOn(globalThis, "fetch");

function visit(path: string) {
  mockHeaders.mockResolvedValue(new Headers({ [ORIGINAL_PATH_HEADER]: path }));
}

beforeEach(() => {
  fetchMock.mockReset();
  fetchMock.mockImplementation(async () => Response.json(ENTERPRISE));
});

test("an auth page gets the enterprise settings, and nothing that needs a session", async () => {
  visit("/auth/login?next=%2Fapp");

  expect(await fetchAuthPageFallbackSS()).toEqual({
    [SWR_KEYS.enterpriseSettings]: ENTERPRISE,
  });
  expect(fetchMock.mock.calls.map(([url]) => String(url))).toEqual([
    expect.stringMatching(/\/enterprise-settings$/),
  ]);
});

test.each(["/app", "/admin/users", "/authors"])(
  "%s gets no data and makes no call",
  async (path) => {
    visit(path);

    expect(await fetchAuthPageFallbackSS()).toEqual({});
    expect(fetchMock).not.toHaveBeenCalled();
  }
);

test("a missing enterprise route is an answer, so a CE sign-in page renders", async () => {
  visit("/auth/login");
  fetchMock.mockImplementation(async () => new Response("", { status: 404 }));

  expect(await fetchAuthPageFallbackSS()).toEqual({
    [SWR_KEYS.enterpriseSettings]: null,
  });
});

test.each([
  ["an error status", async () => new Response("", { status: 500 })],
  ["a dropped connection", async () => Promise.reject(new TypeError("failed"))],
  ["a body that is not JSON", async () => new Response("<html>")],
])("%s leaves the settings to the browser", async (_name, respond) => {
  visit("/auth/login");
  fetchMock.mockImplementation(respond);

  expect(await fetchAuthPageFallbackSS()).toEqual({});
  expect(await fetchEnterpriseSettingsSS()).toBeNull();
});
