import { createComputeQueue } from "./computeQueue";

test("jobs that wait still run when the callback of one job throws", async () => {
  const report = jest.spyOn(console, "error").mockImplementation(() => {});
  const drained = jest.fn();
  const submit = createComputeQueue(async () => null, drained);
  const request = { source: "", state: new Map(), question: "" };
  const { signal } = new AbortController();
  const failure = Error("Broken page");
  const last = jest.fn();
  const queue = submit({
    request,
    signal,
    done: () => {
      throw failure;
    },
  });
  void submit({ request, signal, done: last });
  await queue;
  expect(report).toHaveBeenCalledWith(failure);
  expect(last).toHaveBeenCalledWith(null);
  expect(drained).toHaveBeenCalledTimes(1);
  report.mockRestore();
});
