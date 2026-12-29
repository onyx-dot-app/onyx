import { createCompute } from "./compute";
import type { Computed, ComputeRequest } from "./computeClient";

interface Job {
  request: ComputeRequest;
  done: (result: Computed) => void;
  signal: AbortSignal;
}
const queue = new Set<Job>();
let compute: ReturnType<typeof createCompute> | undefined;
let running = false;

/**
 * `computeClient` for a page that cannot start a worker, such as the mobile
 * card frame. It runs the sandbox on the page's thread, one job at a time.
 * The sandbox's time limit keeps each job short.
 */
export async function requestCompute(job: Job) {
  if (job.signal.aborted) return;
  if (queue.size >= 24) return job.done(null);
  queue.add(job);
  job.signal.addEventListener("abort", () => queue.delete(job), { once: true });
  if (running) return;
  running = true;
  for (let next = first(); next; next = first()) {
    queue.delete(next);
    compute ??= createCompute();
    const result = await compute(next.request);
    if (!next.signal.aborted) next.done(result);
  }
  running = false;
}
const first = () => queue.values().next().value;
