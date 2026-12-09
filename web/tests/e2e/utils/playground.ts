import type { Page } from "@playwright/test";
import { apiLogin } from "@tests/e2e/utils/auth";
import { OnyxApiClient } from "@tests/e2e/utils/onyxApiClient";

export interface PlaygroundSettings {
  application_status?: string;
  playground_sales_cal_link?: string | null;
  playground_sales_email_enabled?: boolean;
}

/** A new playground workspace's creator, signed in, past the onboarding
 * questions. */
export async function signInAsPlaygroundCreator(
  page: Page
): Promise<{ email: string; settings: PlaygroundSettings }> {
  const email = `e2e-${Date.now()}@playground-e2e.com`;
  const password = "TestPassword123!";
  await new OnyxApiClient(page.request).registerUser(email, password);
  await apiLogin(page, email, password);
  await page.request.patch("/api/playground/onboarding", {
    data: { step: "done" },
  });
  const settings: PlaygroundSettings = await (
    await page.request.get("/api/settings")
  ).json();
  return { email, settings };
}
