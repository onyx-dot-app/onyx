import { createSandbox } from "./sandbox";
import { createDilParser } from "./dilParser";
import { evaluateDil } from "./dilRuntime";
import type { ComputeRequest, Computed } from "./computeClient";

/** Runs compute jobs in one sandbox. A card that does not run gives null. */
export function createCompute() {
  const sandbox = createSandbox();
  const parse = createDilParser();
  let baseline:
    | { source: string; question: string; suspect: boolean }
    | undefined;
  return async ({
    source,
    state,
    question,
  }: ComputeRequest): Promise<Computed> => {
    try {
      const run = await sandbox;
      const tree = parse(source);
      const result = evaluateDil(
        tree,
        state,
        state.size ? "" : question,
        false,
        run
      );
      if (!state.size) baseline = { source, question, suspect: result.suspect };
      else {
        if (baseline?.source !== source || baseline.question !== question)
          baseline = {
            source,
            question,
            suspect: evaluateDil(tree, new Map(), question, false, run).suspect,
          };
        result.suspect ||= baseline.suspect;
      }
      return result;
    } catch {
      return null;
    }
  };
}
