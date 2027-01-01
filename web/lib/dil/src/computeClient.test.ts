import { createComputeWorker } from "./createComputeWorker";
import { requestCompute, type ComputeRequest } from "./computeClient";

interface FakeWorker {
  postMessage: jest.Mock<void, [ComputeRequest]>;
  terminate: jest.Mock<void, []>;
  onmessage: ((message: { data: null }) => void) | null;
}
const mockWorker: FakeWorker = {
  postMessage: jest.fn(),
  terminate: jest.fn(),
  onmessage: null,
};
jest.mock("./createComputeWorker", () => ({
  createComputeWorker: jest.fn(() => mockWorker),
}));

it("keeps only the latest pending input and recovers after a stalled worker", async () => {
  const settle = () => jest.advanceTimersByTimeAsync(0);
  jest.useFakeTimers();
  try {
    const worker = mockWorker;
    function submit(value: number) {
      const controller = new AbortController();
      const done = jest.fn();
      requestCompute({
        signal: controller.signal,
        done,
        request: {
          question: "",
          state: new Map([["n", value]]),
          source: "test",
        },
      });
      return { controller, done };
    }
    const first = submit(0);
    first.controller.abort();
    for (let i = 1; i < 99; i++) submit(i).controller.abort();
    const last = submit(99);
    expect(worker.postMessage).toHaveBeenCalledTimes(1);
    worker.onmessage?.({ data: null });
    await settle();
    expect(first.done).not.toHaveBeenCalled();
    expect(worker.postMessage).toHaveBeenCalledTimes(2);
    expect(worker.postMessage.mock.calls[1]?.[0].state.get("n")).toBe(99);
    await jest.advanceTimersByTimeAsync(1500);
    expect(last.done).toHaveBeenCalledWith(null);
    expect(worker.terminate).toHaveBeenCalledTimes(1);
    const fresh = submit(100);
    expect(createComputeWorker).toHaveBeenCalledTimes(2);
    worker.onmessage?.({ data: null });
    await settle();
    expect(fresh.done).toHaveBeenCalledTimes(1);
    jest.runOnlyPendingTimers();
    expect(worker.terminate).toHaveBeenCalledTimes(2);
  } finally {
    jest.useRealTimers();
  }
});
