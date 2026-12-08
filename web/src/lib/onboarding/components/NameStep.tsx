"use client";

import React, { useCallback, useEffect, useState } from "react";
import { Card } from "@opal/components";
import { Section } from "@opal/layouts";
import { OnboardingState, OnboardingActions } from "@/lib/onboarding/types";
import { useUser } from "@/providers/UserProvider";
import { ProfileFields } from "@/lib/users/components";

export interface NameStepProps {
  state: OnboardingState;
  actions: OnboardingActions;
}

/** The profile step: the same Full Name, Nickname and Role rows as account
 *  settings. Next needs a Full Name. */
const NameStep = React.memo(function NameStep({
  actions: onboardingActions,
}: NameStepProps) {
  const { user } = useUser();
  // The typed Full Name, so Next turns on as soon as it is filled. It saves
  // on blur, which pressing Next also causes.
  const [fullName, setFullName] = useState(user?.personalization?.name ?? "");
  const hasFullName = fullName.trim() !== "";
  const { setButtonActive } = onboardingActions;

  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- tells the onboarding reducer whether Next can be pressed, for the saved Full Name on the first render and for each typed change
  useEffect(() => {
    setButtonActive(hasFullName);
  }, [hasFullName, setButtonActive]);

  // Full Name is ready to type in as soon as the step appears.
  const cardRef = useCallback((card: HTMLDivElement | null) => {
    card?.querySelector("input")?.focus();
  }, []);

  return (
    <Card
      ref={cardRef}
      border="solid"
      padding={3}
      rounding={4}
      role="group"
      aria-label="onboarding-name-step"
    >
      <Section alignItems="stretch" gap={1} height="fit">
        <ProfileFields onFullNameChange={setFullName} />
      </Section>
    </Card>
  );
});
NameStep.displayName = "NameStep";

export default NameStep;
