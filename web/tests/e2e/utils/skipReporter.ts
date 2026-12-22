import { relative } from "node:path";
import type {
  FullConfig,
  FullResult,
  Reporter,
  Suite,
  TestCase,
} from "@playwright/test/reporter";
import { EXPECTED_SKIPS } from "../expectedSkips";

const E2E_DIR = `${__dirname}/..`;

/** Undefined when no test.skip or test.fixme ran, for example after a failure in a serial group. */
function skipReason(test: TestCase): string | undefined {
  if (test.outcome() !== "skipped") return undefined;
  const annotation = [
    ...test.annotations,
    ...test.results.flatMap((result) => result.annotations),
  ].find(({ type }) => type === "skip" || type === "fixme");
  return annotation && (annotation.description ?? "no reason");
}

/** Fails the run when a test skips that is not in EXPECTED_SKIPS. */
export default class SkipReporter implements Reporter {
  private suite?: Suite;

  onBegin(_config: FullConfig, suite: Suite): void {
    this.suite = suite;
  }

  async onEnd(): Promise<{ status?: FullResult["status"] }> {
    const unexpected = (this.suite?.allTests() ?? []).flatMap((test) => {
      const reason = skipReason(test);
      if (reason === undefined) return [];
      const [, , , ...titles] = test.titlePath();
      const name = [relative(E2E_DIR, test.location.file), ...titles].join(
        " › "
      );
      const expected = Object.keys(EXPECTED_SKIPS).some((key) =>
        name.startsWith(key)
      );
      return expected ? [] : [`${name} (${reason})`];
    });
    if (unexpected.length === 0) return {};

    console.log(
      `\n${unexpected.length} unexpected skips. Repair the setup, or add the test to tests/e2e/expectedSkips.ts:\n` +
        unexpected.map((line) => `  ${line}\n`).join("")
    );
    return { status: "failed" };
  }
}
