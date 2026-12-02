/**
 * The onboarding sequence, steps 0 to n: step 0 (`PreStep`, the
 * introduction), the numbered steps 1 to n-1, then the final step n
 * (`PostStep`). The counter reads "Step i of n-1" on the numbered steps.
 * Progress is i/n, so the final step is n/n.
 */
export enum OnboardingStep {
  PreStep = "pre-step",
  Name = "name",
  LlmSetup = "llm-setup",
  OptionalSetup = "optional-setup",
  PostStep = "post-step",
}

export interface OnboardingData {
  userName?: string;
  llmProviders?: string[];
  llmApiKey?: string;
}

export interface OnboardingState {
  currentStep: OnboardingStep;
  stepIndex: number;
  /** This user's sequence: admins get every step, members only the name. */
  steps: readonly OnboardingStep[];
  data: OnboardingData;
  isButtonActive: boolean;
  isLoading?: boolean;
  error?: string;
}

export enum OnboardingActionType {
  NEXT_STEP = "NEXT_STEP",
  PREV_STEP = "PREV_STEP",
  GO_TO_STEP = "GO_TO_STEP",
  UPDATE_DATA = "UPDATE_DATA",
  SET_BUTTON_ACTIVE = "SET_BUTTON_ACTIVE",
  SET_LOADING = "SET_LOADING",
  SET_ERROR = "SET_ERROR",
  SET_STEPS = "SET_STEPS",
  RESET = "RESET",
}

export type OnboardingAction =
  | { type: OnboardingActionType.NEXT_STEP }
  | { type: OnboardingActionType.PREV_STEP }
  | { type: OnboardingActionType.GO_TO_STEP; step: OnboardingStep }
  | { type: OnboardingActionType.UPDATE_DATA; payload: Partial<OnboardingData> }
  | { type: OnboardingActionType.SET_BUTTON_ACTIVE; isButtonActive: boolean }
  | { type: OnboardingActionType.SET_LOADING; isLoading: boolean }
  | { type: OnboardingActionType.SET_ERROR; error: string | undefined }
  | {
      type: OnboardingActionType.SET_STEPS;
      steps: readonly OnboardingStep[];
    }
  | { type: OnboardingActionType.RESET };

export type OnboardingActions = {
  nextStep: () => void;
  prevStep: () => void;
  goToStep: (step: OnboardingStep) => void;
  setButtonActive: (active: boolean) => void;
  updateName: (name: string) => void;
  updateData: (data: Partial<OnboardingData>) => void;
  setLoading: (isLoading: boolean) => void;
  setError: (error: string | undefined) => void;
  reset: () => void;
};
