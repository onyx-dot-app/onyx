import { onboardingReducer, initialState } from "@/lib/onboarding/reducer";
import { OnboardingActionType, OnboardingStep } from "@/lib/onboarding/types";
import { MEMBER_STEPS } from "@/lib/onboarding/constants";

describe("onboardingReducer", () => {
  it("keeps navigation within the admin steps", () => {
    const next = { type: OnboardingActionType.NEXT_STEP } as const;
    const back = { type: OnboardingActionType.PREV_STEP } as const;
    expect(onboardingReducer(initialState, back)).toBe(initialState);

    let state = initialState;
    for (const [index, step] of [
      OnboardingStep.Name,
      OnboardingStep.LlmSetup,
      OnboardingStep.OptionalSetup,
      OnboardingStep.PostStep,
    ].entries()) {
      state = onboardingReducer(state, next);
      expect(state.currentStep).toBe(step);
      expect(state.stepIndex).toBe(index + 1);
    }
    expect(onboardingReducer(state, next)).toBe(state);
    expect(onboardingReducer(state, back)).toMatchObject({
      currentStep: OnboardingStep.OptionalSetup,
      stepIndex: 3,
    });
  });

  it("keeps earlier answers when another step saves its data", () => {
    const named = onboardingReducer(initialState, {
      type: OnboardingActionType.UPDATE_DATA,
      payload: { userName: "Alice" },
    });
    const configured = onboardingReducer(named, {
      type: OnboardingActionType.UPDATE_DATA,
      payload: { llmProviders: ["openai", "anthropic"] },
    });
    expect(configured.data).toEqual({
      userName: "Alice",
      llmProviders: ["openai", "anthropic"],
    });
  });

  it("clears progress on reset but keeps the member sequence", () => {
    const resumed = onboardingReducer(
      { ...initialState, steps: MEMBER_STEPS, data: { userName: "Alice" } },
      { type: OnboardingActionType.GO_TO_STEP, step: OnboardingStep.PostStep }
    );
    expect(resumed.currentStep).toBe(OnboardingStep.PostStep);
    expect(resumed.stepIndex).toBe(4);

    const reset = onboardingReducer(
      { ...resumed, isLoading: true, error: "some error" },
      { type: OnboardingActionType.RESET }
    );
    expect(reset).toEqual({
      ...initialState,
      steps: MEMBER_STEPS,
    });
  });
});
