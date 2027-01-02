import type { Route } from "next";
import { OnboardingStep } from "@/lib/onboarding/types";
import { ADMIN_ROUTES } from "@/lib/admin-routes";
import { SvgGlobe, SvgImage, SvgUsers } from "@opal/icons";
import type { IconFunctionComponent } from "@opal/types";
import { LLMProviderName } from "@/lib/languageModels/types";

// Change to `true` to show onboarding on every page load, whatever the user
// has done, to debug it. Keep it `false` in commits.
export const DEBUG_FORCE_ONBOARDING: boolean = false;

// Modules cannot call hooks, so the configs below hold message keys (inside the
// `onboarding` namespace) and the consuming components resolve them with `t`.
type StepConfig = {
  index: number;
  titleKey: string;
};

export const STEP_CONFIG = {
  [OnboardingStep.PreStep]: { index: 0, titleKey: "steps.preStep.title" },
  [OnboardingStep.Name]: { index: 1, titleKey: "steps.name.title" },
  [OnboardingStep.LlmSetup]: { index: 2, titleKey: "steps.llmSetup.title" },
  [OnboardingStep.OptionalSetup]: {
    index: 3,
    titleKey: "steps.optionalSetup.title",
  },
  [OnboardingStep.PostStep]: { index: 4, titleKey: "steps.postStep.title" },
} as const satisfies Record<OnboardingStep, StepConfig>;

/** An admin's steps: the whole sequence. Connect LLM shows as done when a
 *  provider already exists. */
export const ADMIN_STEPS = [
  OnboardingStep.PreStep,
  OnboardingStep.Name,
  OnboardingStep.LlmSetup,
  OnboardingStep.OptionalSetup,
  OnboardingStep.PostStep,
] as const satisfies readonly OnboardingStep[];

/** A member's steps: they set up nothing for the workspace, so only the name. */
export const MEMBER_STEPS = [
  OnboardingStep.PreStep,
  OnboardingStep.Name,
  OnboardingStep.PostStep,
] as const satisfies readonly OnboardingStep[];

/** The playground comes with models set up, so its admins get the member steps. */
export function onboardingSteps(
  isAdmin: boolean,
  isPlayground: boolean
): readonly OnboardingStep[] {
  return isAdmin && !isPlayground ? ADMIN_STEPS : MEMBER_STEPS;
}

/** The step after `step` in `steps`, if any. */
export function nextStepIn<S extends string>(
  steps: readonly S[],
  step: S
): S | undefined {
  const index = steps.indexOf(step);
  return index === -1 ? undefined : steps[index + 1];
}

/** The step before `step` in `steps`, if any. */
export function prevStepIn<S extends string>(
  steps: readonly S[],
  step: S
): S | undefined {
  const index = steps.indexOf(step);
  return index <= 0 ? undefined : steps[index - 1];
}

/** The numbered steps of a sequence: all but the pre-step and post-step. */
function numberedSteps(steps: readonly OnboardingStep[]): OnboardingStep[] {
  return steps.filter(
    (step) =>
      step !== OnboardingStep.PreStep && step !== OnboardingStep.PostStep
  );
}

/** How many numbered steps a sequence has. */
export function totalSteps(steps: readonly OnboardingStep[]): number {
  return numberedSteps(steps).length;
}

/** A numbered step's number (1 to n), or null for the pre-step and post-step. */
export function stepNumber(
  steps: readonly OnboardingStep[],
  step: OnboardingStep
): number | null {
  const index = numberedSteps(steps).indexOf(step);
  return index === -1 ? null : index + 1;
}

/**
 * How full the progress circle is: step i of n is i/(n+1), so the last step
 * still shows one more Next to go. Only the post-step is full (a check).
 */
export function stepProgress(
  steps: readonly OnboardingStep[],
  step: OnboardingStep
): number {
  if (step === OnboardingStep.PostStep) return 100;
  const number = stepNumber(steps, step);
  return number === null ? 0 : (number / (totalSteps(steps) + 1)) * 100;
}

export type FinalSetupItemConfig = {
  titleKey: string;
  descriptionKey: string;
  icon: IconFunctionComponent;
  buttonTextKey: string;
  buttonHref: Route;
};

export const FINAL_SETUP_CONFIG = [
  {
    titleKey: "finalStep.webSearch.title",
    descriptionKey: "finalStep.webSearch.description",
    icon: SvgGlobe,
    buttonTextKey: "finalStep.webSearch.button.label",
    buttonHref: ADMIN_ROUTES.WEB_SEARCH.path,
  },
  {
    titleKey: "finalStep.imageGeneration.title",
    descriptionKey: "finalStep.imageGeneration.description",
    icon: SvgImage,
    buttonTextKey: "finalStep.imageGeneration.button.label",
    buttonHref: ADMIN_ROUTES.AI_PROVIDERS.path,
  },
  {
    titleKey: "finalStep.inviteTeam.title",
    descriptionKey: "finalStep.inviteTeam.description",
    icon: SvgUsers,
    buttonTextKey: "finalStep.inviteTeam.button.label",
    buttonHref: ADMIN_ROUTES.USERS.path,
  },
] as const satisfies readonly FinalSetupItemConfig[];

/** The providers the LLM step offers, in order. The rest are in the admin panel. */
export const ONBOARDING_LLM_PROVIDERS: readonly LLMProviderName[] = [
  LLMProviderName.OPENAI,
  LLMProviderName.ANTHROPIC,
  LLMProviderName.VERTEX_AI,
  LLMProviderName.LITELLM_PROXY,
  LLMProviderName.OLLAMA_CHAT,
  LLMProviderName.LM_STUDIO,
];
