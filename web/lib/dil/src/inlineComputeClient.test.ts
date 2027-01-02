import type { Computed } from "./computeClient";
import { requestCompute } from "./inlineComputeClient";

const source = `<card title="Sales">
<slider id="rate" min={1} max={100} value={10}/>
<compute>return {total: inputs.rate * 1000}</compute>
<metric label="Total" value={result.total}/>
</card>`;
function job(rate: number, signal = new AbortController().signal) {
  let done!: (value: Computed) => void;
  const result = new Promise<Computed>((resolve) => (done = resolve));
  const request = { source, state: new Map([["rate", rate]]), question: "" };
  return { job: { request, done, signal }, result };
}
const total = (result: Computed) =>
  result?.views[0]?.children
    .find((view) => view.tag === "metric")
    ?.props.get("value");

test("runs jobs on the page in order, without a worker", async () => {
  const first = job(2);
  const second = job(3);
  void requestCompute(first.job);
  void requestCompute(second.job);
  expect(total(await first.result)).toBe(2000);
  expect(total(await second.result)).toBe(3000);
});

test("skips a job that is cancelled while it waits", async () => {
  const controller = new AbortController();
  const running = job(4);
  const cancelled = job(5, controller.signal);
  const done = jest.fn();
  cancelled.job.done = done;
  const queue = requestCompute(running.job);
  void requestCompute(cancelled.job);
  controller.abort();
  await queue;
  expect(total(await running.result)).toBe(4000);
  expect(done).not.toHaveBeenCalled();
});

test("ignores a job that is already cancelled", async () => {
  const controller = new AbortController();
  controller.abort();
  const cancelled = job(6, controller.signal);
  const done = jest.fn();
  cancelled.job.done = done;
  await requestCompute(cancelled.job);
  expect(done).not.toHaveBeenCalled();
});

test("refuses a job when 24 jobs wait", async () => {
  // The first job runs at once, so 24 more wait.
  const waiting = Array.from({ length: 26 }, (_, index) => job(index + 1));
  const runs = waiting.map(({ job }) => requestCompute(job));
  expect(await waiting[25]!.result).toBeNull();
  await Promise.all(runs);
  expect(total(await waiting[24]!.result)).toBe(25000);
});

test("drops the result of a job that is cancelled while it runs", async () => {
  const controller = new AbortController();
  const cancelled = job(7, controller.signal);
  const done = jest.fn();
  cancelled.job.done = done;
  const run = requestCompute(cancelled.job);
  controller.abort();
  await run;
  expect(done).not.toHaveBeenCalled();
});

test("gives null for a card that does not run", async () => {
  const broken = job(1);
  broken.job.request = { ...broken.job.request, source: "<card><text>" };
  void requestCompute(broken.job);
  expect(await broken.result).toBeNull();
});
