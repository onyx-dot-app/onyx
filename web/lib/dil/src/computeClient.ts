import { createComputeWorker } from "./createComputeWorker";
import {
  createComputeQueue,
  type Computed,
  type ComputeRequest,
} from "./computeQueue";

export type { Computed, ComputeRequest };

const WORKER_START_MS = 8000;
const JOB_MS = 1500;
const IDLE_MS = 30000;

let worker: Worker | undefined;
let idle: ReturnType<typeof setTimeout> | undefined;
function stop() {
  worker?.terminate();
  worker = undefined;
}

function run(request: ComputeRequest) {
  clearTimeout(idle);
  return new Promise<Computed>((resolve) => {
    const timeout = setTimeout(fail, worker ? JOB_MS : WORKER_START_MS);
    function finish(result: Computed) {
      clearTimeout(timeout);
      if (worker) {
        worker.onmessage = null;
        worker.onerror = null;
        worker.onmessageerror = null;
      }
      resolve(result);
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
      worker.postMessage(request);
    } catch {
      fail();
    }
  });
}

/** Runs a job in the one worker of the page, which stops when it is idle. */
export const requestCompute = createComputeQueue(run, () => {
  idle = setTimeout(stop, IDLE_MS);
});
