/**
 * @jest-environment jsdom
 */
import { FetchError } from "@/lib/fetcher";
import { retryRequest } from "@/lib/retry";

beforeEach(() => jest.useFakeTimers());
afterEach(() => {
  jest.useRealTimers();
  jest.restoreAllMocks();
});

const away = () => new TypeError("Failed to fetch");

test("a request that succeeds is sent one time and leaves no timer", async () => {
  const request = jest.fn(async () => "fine");
  await expect(retryRequest(request)).resolves.toBe("fine");
  expect(request).toHaveBeenCalledTimes(1);
  expect(jest.getTimerCount()).toBe(0);
});

test("asks again until the server is back, with growing waits", async () => {
  jest.spyOn(Math, "random").mockReturnValue(0.5);
  const request = jest
    .fn<Promise<string>, []>()
    .mockRejectedValueOnce(away())
    .mockRejectedValueOnce(new FetchError("Bad gateway", 502, null))
    .mockRejectedValueOnce(new DOMException("Timed out", "TimeoutError"))
    .mockResolvedValue("back");
  const result = retryRequest(request);

  await jest.advanceTimersByTimeAsync(999);
  expect(request).toHaveBeenCalledTimes(1);
  await jest.advanceTimersByTimeAsync(1);
  expect(request).toHaveBeenCalledTimes(2);
  await jest.advanceTimersByTimeAsync(2000);
  expect(request).toHaveBeenCalledTimes(3);
  await jest.advanceTimersByTimeAsync(4000);
  await expect(result).resolves.toBe("back");
});

test("gives up with the last failure after about a minute", async () => {
  jest.spyOn(Math, "random").mockReturnValue(0.5);
  const request = jest.fn(() => Promise.reject(away()));
  const failed = jest.fn();
  void retryRequest(request).catch(failed);
  await jest.advanceTimersByTimeAsync(59_000);
  expect(failed).not.toHaveBeenCalled();
  await jest.advanceTimersByTimeAsync(1000);
  expect(failed).toHaveBeenCalledWith(away());
  expect(request).toHaveBeenCalledTimes(8);
});

test.each([401, 403, 404])(
  "a %d is an answer, not an outage",
  async (status) => {
    const request = jest.fn(() =>
      Promise.reject(new FetchError("Refused", status, null))
    );
    await expect(retryRequest(request)).rejects.toThrow("Refused");
    expect(request).toHaveBeenCalledTimes(1);
  }
);

test("the network coming back ends a long wait soon, not at once", async () => {
  jest.spyOn(Math, "random").mockReturnValue(0.5);
  const request = jest.fn(() => Promise.reject(away()));
  void retryRequest(request).catch(() => {});
  await jest.advanceTimersByTimeAsync(7000);
  expect(request).toHaveBeenCalledTimes(4);
  window.dispatchEvent(new Event("online"));
  await jest.advanceTimersByTimeAsync(1499);
  expect(request).toHaveBeenCalledTimes(4);
  await jest.advanceTimersByTimeAsync(1);
  expect(request).toHaveBeenCalledTimes(5);
});

test("clients that failed together do not ask again together", async () => {
  const times: number[] = [];
  const start = Date.now();
  for (let client = 0; client < 200; client++) {
    let tries = 0;
    void retryRequest(async () => {
      if (++tries === 2) times.push(Date.now() - start);
      throw away();
    }).catch(() => {});
  }
  await jest.advanceTimersByTimeAsync(1500);
  expect(times).toHaveLength(200);
  const fullest = Math.max(
    ...Array.from(
      { length: 15 },
      (_, slot) =>
        times.filter((time) => Math.floor(time / 100) === slot).length
    )
  );
  expect(fullest).toBeLessThan(60);
});

test("stops when nobody wants the result", async () => {
  let wanted = true;
  const request = jest.fn(() => Promise.reject(away()));
  const result = retryRequest(request, () => wanted);
  const failed = expect(result).rejects.toThrow("Failed to fetch");
  await jest.advanceTimersByTimeAsync(0);
  wanted = false;
  await jest.advanceTimersByTimeAsync(1500);
  await failed;
  expect(request).toHaveBeenCalledTimes(1);
});
