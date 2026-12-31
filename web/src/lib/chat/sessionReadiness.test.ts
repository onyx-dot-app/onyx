/**
 * @jest-environment jsdom
 */
import { waitForChatResponseEnd } from "@/lib/chat/sessionReadiness";

function sessionResponse(
  isProcessing: boolean,
  streamId: number | null = null
) {
  return {
    ok: true,
    json: async () => ({
      is_processing: isProcessing,
      current_stream: streamId === null ? null : { stream_id: streamId },
    }),
  } as Response;
}

beforeEach(() => {
  jest.useFakeTimers();
});

afterEach(() => {
  jest.useRealTimers();
  jest.restoreAllMocks();
});

test("waits through setup, generation, and storage before releasing all callers", async () => {
  const fetchSpy = jest
    .spyOn(global, "fetch")
    .mockResolvedValueOnce(sessionResponse(true))
    .mockResolvedValueOnce(sessionResponse(true, 42))
    .mockResolvedValueOnce(sessionResponse(false));
  const check = waitForChatResponseEnd("session", 42);
  expect(waitForChatResponseEnd("session", 42)).toBe(check);
  const completed = jest.fn();
  void check.then(completed);

  await jest.advanceTimersByTimeAsync(1000);
  expect(completed).not.toHaveBeenCalled();
  await jest.advanceTimersByTimeAsync(1000);
  await check;
  expect(completed).toHaveBeenCalledTimes(1);
  expect(fetchSpy).toHaveBeenCalledTimes(3);
});

test("a failed status request never reports idle and is sent again", async () => {
  const fetchSpy = jest
    .spyOn(global, "fetch")
    .mockResolvedValueOnce(new Response(null, { status: 503 }))
    .mockResolvedValueOnce(sessionResponse(false));
  const check = waitForChatResponseEnd("failed-session");
  await jest.advanceTimersByTimeAsync(1500);
  await expect(check).resolves.toBeNull();
  expect(fetchSpy).toHaveBeenCalledTimes(2);
});

test("healthy long-running work stays busy beyond two minutes", async () => {
  const fetchSpy = jest
    .spyOn(global, "fetch")
    .mockResolvedValue(sessionResponse(true));
  const completed = jest.fn();
  const check = waitForChatResponseEnd("research-session");
  void check.then(completed);
  await jest.advanceTimersByTimeAsync(180_000);
  expect(completed).not.toHaveBeenCalled();
  fetchSpy.mockResolvedValue(sessionResponse(false));
  await jest.advanceTimersByTimeAsync(1000);
  await check;
  expect(completed).toHaveBeenCalledTimes(1);
});

test("a response without a valid processing state never reports idle", async () => {
  jest.spyOn(global, "fetch").mockResolvedValue({
    ok: true,
    json: async () => ({}),
  } as Response);
  const failed = expect(
    waitForChatResponseEnd("invalid-session")
  ).rejects.toThrow("Session readiness response is invalid");
  await jest.advanceTimersByTimeAsync(95_000);
  await failed;
});
