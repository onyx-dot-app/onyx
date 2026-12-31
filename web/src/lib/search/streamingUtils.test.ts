import {
  fetchStream,
  handleSSEStream,
  STREAM_SILENCE_LIMIT_MS,
} from "@/lib/search/streamingUtils";
import type { Packet } from "@/app/app/services/streamingModels";

const HEARTBEAT = `${JSON.stringify({ placement: { turn_index: 0 }, obj: { type: "chat_heartbeat" } })}\n`;

function openStream() {
  let send: (line: string) => void = () => {};
  const cancelled = jest.fn();
  const response = new Response(
    new ReadableStream<Uint8Array>({
      start(controller) {
        send = (line) => controller.enqueue(new TextEncoder().encode(line));
      },
      cancel: cancelled,
    })
  );
  const packets: Packet[] = [];
  const failed = jest.fn();
  void (async () => {
    for await (const packet of handleSSEStream<Packet>(response))
      packets.push(packet);
  })().catch(failed);
  return { send: (line: string) => send(line), cancelled, packets, failed };
}

beforeEach(() => jest.useFakeTimers());
afterEach(() => jest.useRealTimers());

test("a stream that misses three heartbeats fails and closes its connection", async () => {
  const { send, cancelled, packets, failed } = openStream();
  send(HEARTBEAT);
  await jest.advanceTimersByTimeAsync(STREAM_SILENCE_LIMIT_MS - 1);
  expect(packets).toHaveLength(1);
  expect(failed).not.toHaveBeenCalled();
  await jest.advanceTimersByTimeAsync(1);
  expect(failed).toHaveBeenCalledTimes(1);
  expect(cancelled).toHaveBeenCalledTimes(1);
});

test("a quiet stream with heartbeats stays open", async () => {
  const { send, packets, failed } = openStream();
  for (let beat = 0; beat < 20; beat++) {
    send(HEARTBEAT);
    await jest.advanceTimersByTimeAsync(15_000);
  }
  expect(packets).toHaveLength(20);
  expect(failed).not.toHaveBeenCalled();
});

test("the preparation of a turn, which sends no heartbeat, has no limit", async () => {
  const { send, packets, failed } = openStream();
  await jest.advanceTimersByTimeAsync(2 * STREAM_SILENCE_LIMIT_MS);
  expect(failed).not.toHaveBeenCalled();
  send(HEARTBEAT);
  await jest.advanceTimersByTimeAsync(0);
  expect(packets).toHaveLength(1);
});

describe("fetchStream", () => {
  let requests: AbortSignal[];
  beforeEach(() => {
    requests = [];
    // Any stream endpoint: the server never sends its headers.
    jest.spyOn(global, "fetch").mockImplementation((_, init) => {
      const signal = init!.signal!;
      requests.push(signal);
      return new Promise((_resolve, reject) =>
        signal.addEventListener("abort", () => reject(signal.reason))
      );
    });
  });
  afterEach(() => jest.restoreAllMocks());

  test("aborts a request that gets no headers, so a second try leaves one open", async () => {
    const view = new AbortController();
    const first = expect(fetchStream("/stream", view.signal)).rejects.toThrow(
      "The connection stopped responding."
    );
    await jest.advanceTimersByTimeAsync(STREAM_SILENCE_LIMIT_MS);
    await first;
    const second = fetchStream("/stream", view.signal);
    expect(requests.map((signal) => signal.aborted)).toEqual([true, false]);
    expect(view.signal.aborted).toBe(false);

    const closed = expect(second).rejects.toHaveProperty("name", "AbortError");
    view.abort();
    await closed;
    expect(requests[1]!.aborted).toBe(true);
  });

  test("the caller's signal closes an open stream, which the time limit does not", async () => {
    const view = new AbortController();
    jest.mocked(global.fetch).mockImplementation(async (_, init) => {
      requests.push(init!.signal!);
      return new Response("");
    });
    await fetchStream("/stream", view.signal);
    await jest.advanceTimersByTimeAsync(2 * STREAM_SILENCE_LIMIT_MS);
    expect(requests[0]!.aborted).toBe(false);
    view.abort();
    expect(requests[0]!.aborted).toBe(true);
  });
});
