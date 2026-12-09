import { test } from "@playwright/test";
import { AdminNewDocumentSetPage } from "@tests/e2e/pages/AdminNewDocumentSetPage";
import { AgentEditorPage } from "@tests/e2e/pages/AgentEditorPage";
import { GuidedAgentPickerPage } from "@tests/e2e/pages/GuidedAgentPickerPage";
import { PlaygroundLoginPage } from "@tests/e2e/pages/PlaygroundLoginPage";
import { PlaygroundOnboardingPage } from "@tests/e2e/pages/PlaygroundOnboardingPage";
import { apiLogin } from "@tests/e2e/utils/auth";
import { OnyxApiClient } from "@tests/e2e/utils/onyxApiClient";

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
    // Each sign-up makes a new workspace, whose first user is its creator.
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
    await onboarding.expectIndexing();
    await onboarding.goToChat();
    await onboarding.expectClosed();
  });

  test("the creator makes an agent from a template", async ({ page }) => {
    const email = `e2e-${Date.now()}@playground-e2e.com`;
    const password = "TestPassword123!";
    const api = new OnyxApiClient(page.request);
    await api.registerUser(email, password);
    await apiLogin(page, email, password);
    await api.finishPlaygroundOnboarding("hr");
    await api.createFileConnector("Handbook files");
    const picker = new GuidedAgentPickerPage(page);
    const editor = new AgentEditorPage(page);
    const newSet = new AdminNewDocumentSetPage(page);

    await picker.goto();
    await picker.expectTemplates([
      "HR helper",
      "New-hire guide",
      "Policy checker",
    ]);
    await picker.pick("HR helper");
    await editor.expectGuided("HR helper");

    // The creator's edits survive a trip to make a document set.
    await editor.fill({ name: "Leave helper" });
    await editor.openNewDocumentSet();
    await newSet.expectOpen();
    await newSet.create("Handbook", "Handbook files");
    await editor.waitForReturnFromDocumentSet();
    await editor.expectEditsKept("Leave helper");

    await editor.addDocumentSet("Handbook");
    await editor.create();
    await editor.goBackToPlainEditor();
    await picker.expectClosedBeside("Leave helper");
  });
});
