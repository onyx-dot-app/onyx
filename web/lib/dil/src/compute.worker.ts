import { createCompute } from "./compute";
import type { ComputeRequest } from "./computeClient";

const compute = createCompute();
self.onmessage = async ({ data }: MessageEvent<ComputeRequest>) => {
  self.postMessage(await compute(data));
};
