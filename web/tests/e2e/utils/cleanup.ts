/**
 * Runs the steps in order. A step that throws does not stop the later ones, so
 * one failure cannot leave the other resources behind. Throws at the end when
 * any step failed.
 */
export async function runCleanup(
  steps: Array<() => Promise<unknown>>
): Promise<void> {
  const failures: string[] = [];
  for (const step of steps) {
    try {
      await step();
    } catch (error) {
      failures.push(error instanceof Error ? error.message : String(error));
    }
  }
  if (failures.length > 0) {
    throw new Error(`Cleanup failed:\n${failures.join("\n")}`);
  }
}
