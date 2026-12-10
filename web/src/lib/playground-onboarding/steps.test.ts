import {
  nextStep,
  previousStep,
  stepNumber,
} from "@/lib/playground-onboarding/steps";

describe("playground onboarding steps", () => {
  test("move through the questions in order", () => {
    expect(nextStep("role")).toBe("team_size");
    expect(nextStep("industry")).toBe("source");
    expect(nextStep("source")).toBeUndefined();
    expect(nextStep("done")).toBeUndefined();
    expect(previousStep("team_size")).toBe("role");
    expect(previousStep("role")).toBeUndefined();
  });

  test("count only the steps the creator answers", () => {
    expect(stepNumber("role")).toBe(1);
    expect(stepNumber("source")).toBe(5);
    expect(stepNumber("indexing")).toBeUndefined();
  });
});
