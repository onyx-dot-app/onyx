import { MAX_QUEUED_PROGRAMS } from "./limits";
import type { evaluateDil } from "./dilRuntime";
import type { Scalar } from "./expressions";

export interface ComputeRequest {
  source: string;
  state: Map<string, Scalar>;
  question: string;
}
export type Computed = ReturnType<typeof evaluateDil> | null;
export interface Job {
  request: ComputeRequest;
  done: (result: Computed) => void;
  signal: AbortSignal;
}

/**
 * Runs compute jobs one at a time, in order. An aborted job never runs or
 * answers, so only the last of several slider events does. `run` never
 * rejects; null means that the card does not run. `drained` runs after the
 * last job.
 */
export function createComputeQueue(
  run: (request: ComputeRequest) => Promise<Computed>,
  drained?: () => void
): (job: Job) => void | Promise<void> {
  const queue = new Set<Job>();
  let running = false;
  const first = () => queue.values().next().value;
  return async (job: Job) => {
    if (job.signal.aborted) return;
    for (const waiting of queue)
      if (waiting.signal.aborted) queue.delete(waiting);
    if (queue.size >= MAX_QUEUED_PROGRAMS) return job.done(null);
    queue.add(job);
    if (running) return;
    running = true;
    for (let next = first(); next; next = first()) {
      queue.delete(next);
      if (next.signal.aborted) continue;
      const result = await run(next.request);
      if (next.signal.aborted) continue;
      try {
        next.done(result);
      } catch (error) {
        // The jobs that wait must still run.
        console.error(error);
      }
    }
    running = false;
    drained?.();
  };
}
