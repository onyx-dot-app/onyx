import { createSandbox } from "./core/sandbox";
import { createDilParser } from "./core/dilParser";
import { evaluateDil } from "./core/dilRuntime";
import type { ComputeRequest } from "./computeClient";

const sandbox = createSandbox();
const parse = createDilParser();
let baseline:
  | { source: string; question: string; suspect: boolean }
  | undefined;
self.onmessage = async ({ data }: MessageEvent<ComputeRequest>) => {
  try {
    const { source, state, question } = data;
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
    self.postMessage(result);
  } catch {
    self.postMessage(null);
  }
};
