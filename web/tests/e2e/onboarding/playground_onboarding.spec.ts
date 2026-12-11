import { type Page, test } from "@tests/e2e/fixtures/base";
import { GettingStartedCard } from "@tests/e2e/pages/GettingStartedCard";
import { PlaygroundLoginPage } from "@tests/e2e/pages/PlaygroundLoginPage";
import { PlaygroundOnboardingPage } from "@tests/e2e/pages/PlaygroundOnboardingPage";
import { apiLogin } from "@tests/e2e/utils/auth";
import { OnyxApiClient } from "@tests/e2e/utils/onyxApiClient";

/** Signs up a new workspace, whose first user is its creator, and answers
 * onboarding for HR up to the uploaded first source. */
async function onboardNewCreator(
  page: Page
): Promise<PlaygroundOnboardingPage> {
  const email = `e2e-${Date.now()}@playground-e2e.com`;
  const password = "TestPassword123!";
  await new OnyxApiClient(page.request).registerUser(email, password);
  await apiLogin(page, email, password);
  const onboarding = new PlaygroundOnboardingPage(page);
  await onboarding.goto();
  await onboarding.answer("What is your role?", "Something else");
  await onboarding.answer("How big is your team?", "2 to 10");
  await onboarding.answer(
    "What do you want Onyx to answer?",
    "Policies and HR"
  );
  await onboarding.answerIndustry("Software");
  await onboarding.uploadFirstSource(
    "handbook.txt",
    "Parental leave is 16 weeks, paid."
  );
  return onboarding;
}

// Needs a playground deployment (IS_PLAYGROUND, MULTI_TENANT, magic link on).
test.describe("Playground onboarding @playground", () => {
  test.skip(
    process.env.PLAYGROUND_E2E !== "1",
    "Set PLAYGROUND_E2E=1 against a playground deployment."
  );

  test.beforeEach(async ({ page }) => {
    await page.context().clearCookies();
  });

  test("the sign-in card sends a sign-in link", async ({ page }) => {
    const login = new PlaygroundLoginPage(page);

    await login.goto();
    await login.expectCard();
    await login.requestLink(`e2e-${Date.now()}@playground-e2e.com`);
    await login.expectLinkSent();
  });

  test("a new creator answers, uploads a file and reaches chat", async ({
    page,
  }) => {
    const onboarding = await onboardNewCreator(page);

    await onboarding.expectIndexing();
    await onboarding.goToChat();
    await onboarding.expectClosed();
  });

  test("the getting-started card follows what the creator does", async ({
    page,
  }) => {
    const api = new OnyxApiClient(page.request);
    const checklist = new GettingStartedCard(page);
    const onboarding = await onboardNewCreator(page);
    await onboarding.goToChat();
    // Closing saves onboarding as done; the card waits for that.
    await onboarding.expectClosed();

    await checklist.goto();
    await checklist.expectDone("Connect a source");
    await checklist.expectOpen("Ask a question");
    await checklist.expectOpen("Build an agent");

    // The step follows what exists: an agent ticks it, deleting it un-ticks.
    const agentId = await api.createAgent("Leave helper");
    await checklist.goto();
    await checklist.expectDone("Build an agent");
    await api.deleteAgent(agentId);
    await checklist.goto();
    await checklist.expectOpen("Build an agent");

    await checklist.openFromRail();
  });
});
