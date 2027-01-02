import { createCompute } from "./compute";
import { createComputeQueue } from "./computeQueue";

let compute: ReturnType<typeof createCompute> | undefined;

/**
 * `computeClient` for a page that cannot start a worker, such as the mobile
 * card frame. It runs the sandbox on the page's thread, so use it only in a
 * page that holds nothing but the card (see `createSandbox`).
 */
export const requestCompute = createComputeQueue((request) => {
  compute ??= createCompute();
  return compute(request);
});
