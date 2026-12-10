import { errorHandlingFetchWith } from "@/lib/fetcher";
import { SWR_KEYS } from "@/lib/swr-keys";
import type {
  OnboardingUpdate,
  PlaygroundOnboarding,
} from "@/lib/playground-onboarding/types";

export function updateOnboarding(
  update: OnboardingUpdate
): Promise<PlaygroundOnboarding> {
  return errorHandlingFetchWith<PlaygroundOnboarding>(
    SWR_KEYS.playgroundOnboarding,
    {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(update),
    }
  );
}

/** Asks the server to look up the creator's company. It asks once per workspace. */
export function runCompanyLookup(): Promise<PlaygroundOnboarding> {
  return errorHandlingFetchWith<PlaygroundOnboarding>(
    `${SWR_KEYS.playgroundOnboarding}/company-lookup`,
    { method: "POST" }
  );
}
