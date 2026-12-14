import type { Page } from "@playwright/test";
import { apiLogin } from "@tests/e2e/utils/auth";
import { OnyxApiClient } from "@tests/e2e/utils/onyxApiClient";
import type { Settings } from "@/lib/settings/types";

/** A new playground workspace's creator, signed in, past the onboarding
 * questions. */
export async function signInAsPlaygroundCreator(
  page: Page
): Promise<{ email: string; settings: Settings }> {
  const email = `e2e-${Date.now()}@playground-e2e.com`;
  const password = "TestPassword123!";
  await new OnyxApiClient(page.request).registerUser(email, password);
  await apiLogin(page, email, password);
  await page.request.patch("/api/playground/onboarding", {
    data: { step: "done" },
  });
  const settings: Settings = await (
    await page.request.get("/api/settings")
  ).json();
  return { email, settings };
}
