import { createComputeWorker } from "./createComputeWorker";
import type { evaluateDil } from "./core/dilRuntime";
import type { Scalar } from "./core/expressions";

export interface ComputeRequest {
  source: string;
  state: Map<string, Scalar>;
  question: string;
}
export type Computed = ReturnType<typeof evaluateDil> | null;
interface Job {
  request: ComputeRequest;
  done: (result: Computed) => void;
  signal: AbortSignal;
}
const queue = new Set<Job>();
let worker: Worker | undefined;
let running = false;
let idle: ReturnType<typeof setTimeout> | undefined;
function stop() {
  worker?.terminate();
  worker = undefined;
}

// One worker for the transcript. Coalesce slider events and discard stale replies.
function next() {
  if (running) return;
  clearTimeout(idle);
  const job = queue.values().next().value;
  if (!job) {
    idle = setTimeout(stop, 30000);
    return;
  }
  queue.delete(job);
  running = true;
  const timeout = setTimeout(fail, worker ? 1500 : 8000);
  function finish(result: Computed) {
    clearTimeout(timeout);
    if (worker) {
      worker.onmessage = null;
      worker.onerror = null;
      worker.onmessageerror = null;
    }
    running = false;
    if (job && !job.signal.aborted) job.done(result);
    next();
  }
  function fail() {
    stop();
    finish(null);
  }
  try {
    worker ??= createComputeWorker();
    worker.onmessage = (event: MessageEvent<Computed>) => finish(event.data);
    worker.onerror = fail;
    worker.onmessageerror = fail;
    worker.postMessage(job.request);
  } catch {
    fail();
  }
}

export function requestCompute(job: Job) {
  if (job.signal.aborted) return;
  if (queue.size >= 24) {
    job.done(null);
    return;
  }
  queue.add(job);
  job.signal.addEventListener("abort", () => queue.delete(job), { once: true });
  next();
}
