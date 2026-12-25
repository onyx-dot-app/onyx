/**
 * @jest-environment jsdom
 */
import { loadCatalog } from "@/i18n/catalog";

const MESSAGES = { common: { save: "Save" } };
const fetchMock = jest.spyOn(globalThis, "fetch");

function answer(status: number, body: unknown) {
  return { ok: status < 400, status, json: async () => body };
}

beforeEach(() => fetchMock.mockReset());

test("the browser loads a catalog one time", async () => {
  fetchMock.mockResolvedValue(answer(200, MESSAGES) as Response);

  const first = loadCatalog("en", "/en.1.json");

  expect(loadCatalog("en", "/en.1.json")).toBe(first);
  expect(await first).toEqual(MESSAGES);
  expect(fetchMock).toHaveBeenCalledTimes(1);
});

test("a new catalog file is a new request", async () => {
  fetchMock.mockResolvedValue(answer(200, MESSAGES) as Response);

  await loadCatalog("en", "/en.2.json");
  await loadCatalog("en", "/en.3.json");

  expect(fetchMock).toHaveBeenCalledTimes(2);
});

describe("a catalog that fails to load", () => {
  let consoleWarn: jest.SpyInstance;

  beforeEach(() => {
    jest.useFakeTimers();
    consoleWarn = jest.spyOn(console, "warn").mockImplementation(() => {});
  });
  afterEach(() => jest.useRealTimers());

  test("loads on a later attempt", async () => {
    fetchMock.mockRejectedValueOnce(new TypeError("Failed to fetch"));
    fetchMock.mockResolvedValueOnce(answer(404, {}) as Response);
    fetchMock.mockResolvedValueOnce(answer(200, MESSAGES) as Response);

    const catalog = loadCatalog("en", "/en.4.json");
    await jest.runAllTimersAsync();

    expect(await catalog).toEqual(MESSAGES);
    expect(consoleWarn).toHaveBeenCalledTimes(2);
  });

  test("is asked for again by the next render", async () => {
    fetchMock.mockResolvedValue(answer(404, {}) as Response);
    const failed = expect(loadCatalog("en", "/en.5.json")).rejects.toThrow(
      "404"
    );
    await jest.runAllTimersAsync();
    await failed;

    fetchMock.mockResolvedValue(answer(200, MESSAGES) as Response);
    expect(await loadCatalog("en", "/en.5.json")).toEqual(MESSAGES);
    expect(consoleWarn).toHaveBeenCalledTimes(2);
  });
});
