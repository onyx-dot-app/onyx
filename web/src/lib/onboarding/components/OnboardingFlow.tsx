"use client";

import { memo, useState } from "react";
import { Presence, type PresenceSwapDirection } from "@opal/components";
import { StickyBox } from "@opal/layouts";
import OnboardingHeader from "@/lib/onboarding/components/OnboardingHeader";
import NameStep from "@/lib/onboarding/components/NameStep";
import LLMStep from "@/lib/onboarding/components/LLMStep";
import FinalStep from "@/lib/onboarding/components/FinalStep";
import { STEP_CONFIG } from "@/lib/onboarding/constants";
import {
  OnboardingActions,
  OnboardingState,
  OnboardingStep,
} from "@/lib/onboarding/types";
import { useUser } from "@/providers/UserProvider";

type OnboardingFlowProps = {
  handleHideOnboarding: () => void;
  handleFinishOnboarding: () => void;
  state: OnboardingState;
  actions: OnboardingActions;
};

interface StepContentProps {
  step: OnboardingStep;
  state: OnboardingState;
  actions: OnboardingActions;
}

/** The card for one step. The pre-step and post-step have none, so moving to
 *  the post-step animates the last card out and leaves nothing behind. */
function StepContent({ step, state, actions }: StepContentProps) {
  switch (step) {
    case OnboardingStep.Name:
      return <NameStep />;
    case OnboardingStep.LlmSetup:
      return <LLMStep state={state} actions={actions} />;
    case OnboardingStep.OptionalSetup:
      return <FinalStep />;
    default:
      return null;
  }
}

const OnboardingFlowInner = ({
  handleHideOnboarding,
  handleFinishOnboarding,
  state: onboardingState,
  actions: onboardingActions,
}: OnboardingFlowProps) => {
  const { user } = useUser();

  // One step shows at a time. The swap direction follows the step order.
  const [lastStep, setLastStep] = useState(onboardingState.currentStep);
  const [direction, setDirection] = useState<PresenceSwapDirection>("forward");
  if (onboardingState.currentStep !== lastStep) {
    setDirection(
      STEP_CONFIG[onboardingState.currentStep].index >
        STEP_CONFIG[lastStep].index
        ? "forward"
        : "back"
    );
    setLastStep(onboardingState.currentStep);
  }

  // The parent decides when the flow shows, and keeps it rendered while it
  // animates out.
  if (!user) return null;

  return (
    <div
      className="flex flex-col items-stretch justify-center w-full gap-2"
      aria-label="onboarding-flow"
    >
      {/* The step counter and its Back and Next stay in reach while a long
          step scrolls under them. */}
      <StickyBox.Item stick="top" shadow>
        <OnboardingHeader
          state={onboardingState}
          actions={onboardingActions}
          handleHideOnboarding={handleHideOnboarding}
          handleFinishOnboarding={handleFinishOnboarding}
        />
      </StickyBox.Item>
      <Presence.Swap
        swapKey={onboardingState.currentStep}
        direction={direction}
      >
        <StepContent
          step={onboardingState.currentStep}
          state={onboardingState}
          actions={onboardingActions}
        />
      </Presence.Swap>
    </div>
  );
};

const OnboardingFlow = memo(OnboardingFlowInner);
export default OnboardingFlow;
