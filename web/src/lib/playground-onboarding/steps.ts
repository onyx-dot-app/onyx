import { nextStepIn, prevStepIn } from "@/lib/onboarding/constants";
import type { OnboardingStep } from "@/lib/playground-onboarding/types";

/** The steps the creator moves through, in order. "Step n of 5" counts these. */
export const ONBOARDING_STEPS: readonly OnboardingStep[] = [
  "role",
  "team_size",
  "use_case",
  "industry",
  "source",
];

/** The step after `step`, or undefined after the last one. */
export function nextStep(step: OnboardingStep): OnboardingStep | undefined {
  return nextStepIn(ONBOARDING_STEPS, step);
}

/** The step before `step`, or undefined on the first one. */
export function previousStep(step: OnboardingStep): OnboardingStep | undefined {
  return prevStepIn(ONBOARDING_STEPS, step);
}

/** Where `step` sits in the counted steps: 1-based, or undefined past them. */
export function stepNumber(step: OnboardingStep): number | undefined {
  const index = ONBOARDING_STEPS.indexOf(step);
  return index === -1 ? undefined : index + 1;
}

/** Where onboarding shows; the admin pages bring the creator back here. */
export const ONBOARDING_PATH = "/app";
