import {
  OnboardingState,
  OnboardingAction,
  OnboardingActionType,
  OnboardingStep,
} from "@/lib/onboarding/types";
import {
  ADMIN_STEPS,
  STEP_CONFIG,
  nextStepIn,
  prevStepIn,
} from "@/lib/onboarding/constants";

export const initialState: OnboardingState = {
  currentStep: OnboardingStep.PreStep,
  stepIndex: 0,
  steps: ADMIN_STEPS,
  data: {},
  isButtonActive: true,
  isLoading: false,
};

// Steps that ask nothing of the user, so their button is always active.
function asksNothing(step: OnboardingStep): boolean {
  return (
    step === OnboardingStep.OptionalSetup || step === OnboardingStep.PostStep
  );
}

export function onboardingReducer(
  state: OnboardingState,
  action: OnboardingAction
): OnboardingState {
  switch (action.type) {
    case OnboardingActionType.NEXT_STEP: {
      const nextStep = nextStepIn(state.steps, state.currentStep);
      if (!nextStep) return state;
      return {
        ...state,
        currentStep: nextStep,
        stepIndex: STEP_CONFIG[nextStep].index,
        isButtonActive: asksNothing(nextStep) ? true : state.isButtonActive,
        error: undefined,
      };
    }

    case OnboardingActionType.PREV_STEP: {
      const prevStep = prevStepIn(state.steps, state.currentStep);
      if (!prevStep) return state;

      return {
        ...state,
        currentStep: prevStep,
        stepIndex: STEP_CONFIG[prevStep].index,
        error: undefined,
      };
    }

    case OnboardingActionType.GO_TO_STEP:
      return {
        ...state,
        currentStep: action.step,
        stepIndex: STEP_CONFIG[action.step].index,
        isButtonActive: asksNothing(action.step) ? true : state.isButtonActive,
        error: undefined,
      };

    case OnboardingActionType.UPDATE_DATA:
      return {
        ...state,
        data: { ...state.data, ...action.payload },
      };

    case OnboardingActionType.SET_BUTTON_ACTIVE:
      return {
        ...state,
        isButtonActive: action.isButtonActive,
      };

    case OnboardingActionType.SET_LOADING:
      return {
        ...state,
        isLoading: action.isLoading,
      };

    case OnboardingActionType.SET_ERROR:
      return {
        ...state,
        error: action.error,
      };

    case OnboardingActionType.SET_STEPS:
      // A step outside the new sequence would leave Next and Back with
      // nowhere to go.
      return action.steps.includes(state.currentStep)
        ? { ...state, steps: action.steps }
        : {
            ...state,
            steps: action.steps,
            currentStep: OnboardingStep.PreStep,
            stepIndex: 0,
            // The intro asks nothing, so Next starts enabled, as in RESET.
            isButtonActive: true,
          };

    case OnboardingActionType.RESET:
      return { ...initialState, steps: state.steps };

    default:
      return state;
  }
}
