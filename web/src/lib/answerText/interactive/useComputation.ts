import { useEffect, useState } from "react";
import type { Computed, ComputeRequest } from "@onyx-ai/dil/computeClient";

export function useComputation({ source, state, question }: ComputeRequest) {
  const [answer, setAnswer] = useState<ComputeRequest & { output: Computed }>();
  useEffect(() => {
    if (!source) return;
    const controller = new AbortController();
    const request = { source, state, question };
    const done = (output: Computed) => setAnswer({ ...request, output });
    void import("@onyx-ai/dil/computeClient")
      .then(({ requestCompute }) =>
        requestCompute({ request, done, signal: controller.signal })
      )
      .catch(() => {
        if (!controller.signal.aborted) done(null);
      });
    return () => controller.abort();
  }, [source, state, question]);
  if (!source || answer?.source !== source || answer.question !== question)
    return;
  return { output: answer.output, pending: answer.state !== state };
}
