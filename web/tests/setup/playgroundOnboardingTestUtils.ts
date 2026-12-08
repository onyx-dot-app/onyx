import type { PlaygroundOnboarding } from "@/lib/playground-onboarding/types";

/** The user id the playground test records name as the workspace creator. */
export const ONBOARDING_CREATOR = "user-1";

/** The creator's onboarding record before any answer. */
export function onboardingRecord(
  fields: Partial<PlaygroundOnboarding> = {}
): PlaygroundOnboarding {
  return {
    owner_user_id: ONBOARDING_CREATOR,
    role: null,
    team_size: null,
    use_case: null,
    industry: null,
    company_confirmed: null,
    company: null,
    lookup_done: true,
    step: "role",
    source_skipped: false,
    completed_at: null,
    agent_picker_dismissed: false,
    ...fields,
  };
}

/** The creator's onboarding record once an HR workspace has finished it. */
export function finishedOnboardingRecord(
  fields: Partial<PlaygroundOnboarding> = {}
): PlaygroundOnboarding {
  return onboardingRecord({
    role: "other",
    team_size: "two_to_ten",
    use_case: "hr",
    industry: "software",
    company_confirmed: false,
    step: "done",
    ...fields,
  });
}
