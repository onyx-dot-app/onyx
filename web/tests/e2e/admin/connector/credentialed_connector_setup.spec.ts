import { test, expect } from "@tests/e2e/fixtures/base";
import { OnyxApiClient } from "@tests/e2e/utils/onyxApiClient";
import { ConnectorSetupPage } from "@tests/e2e/admin/connector/ConnectorSetupPage";

/**
 * The credential gate on the single-page connector setup: for a source that
 * needs a credential, the configuration and Connect stay disabled until a
 * credential is selected and the credential-bound fields (for Confluence, the
 * site URL) form a valid combination with it, and the connector checks pass.
 * While the checks are the next step, the header offers Start Checks in place
 * of Connect. Once the required fields are filled, Connect enables.
 *
 * Confluence is the source because it needs a credential and the credential
 * endpoint stores the JSON without contacting the source, so a placeholder
 * credential can be created and cleaned up through the API. A test that
 * clicks Create answers the request itself, since a real one would validate
 * against a real Confluence instance. The checks are mocked for the same reason.
 */
const SOURCE = "confluence";
const WIKI_BASE = "https://example.atlassian.net/wiki";
const OTHER_WIKI_BASE = "https://other-example.atlassian.net/wiki";
const OPTIONAL_CHECK = "Page comments are readable";
// The scope tab that needs no spaces, pages or query.
const SCOPE_EVERYTHING = "Index Everything";

test.describe("Credentialed connector setup", () => {
  let credentialName: string;
  let credentialId: number;
  // Every credential a test creates, deleted after the test.
  let credentialIds: number[] = [];

  test.beforeEach(async ({ page }) => {
    credentialName = `Confluence Credential E2E ${Date.now()}`;
    const apiClient = new OnyxApiClient(page.request);
    credentialId = await apiClient.createCredential(SOURCE, credentialName, {
      confluence_username: "e2e@example.com",
      confluence_access_token: "placeholder",
    });
    credentialIds = [credentialId];
  });

  test.afterEach(async ({ page }) => {
    const apiClient = new OnyxApiClient(page.request);
    for (const credentialId of credentialIds) {
      try {
        await apiClient.deleteCredential(credentialId);
      } catch (error) {
        console.warn(`Failed to clean up credential ${credentialId}: ${error}`);
      }
    }
    credentialIds = [];
  });

  test("a credential unlocks the configuration; Connect waits for the binding check and the checks", async ({
    page,
  }) => {
    const setupPage = new ConnectorSetupPage(page, SOURCE);
    await setupPage.mockChecks();
    await setupPage.goto();

    // Every section is on the page at once, but without a credential the
    // configuration is disabled and so is Connect.
    await expect(setupPage.credentialRow(credentialId)).toBeVisible({
      timeout: 10_000,
    });
    await expect(setupPage.connectorNameInput).toBeDisabled();
    await expect(setupPage.createConnectorButton).toBeDisabled();
    await expect(setupPage.startChecksButton).toBeDisabled();

    await setupPage.selectCredential(credentialId);

    // A selected credential unlocks the configuration. Connect waits for the
    // bound site URL, which is still empty, and for the checks.
    await expect(setupPage.connectorNameInput).toBeEnabled();
    await setupPage.connectorNameInput.fill(`Confluence E2E ${Date.now()}`);
    await expect(setupPage.createConnectorButton).toBeDisabled();

    // The bound field sits above the credential. Once it is filled and the
    // binding check passes, the checks can start; once they pass, Connect
    // enables.
    const siteUrl = setupPage.textField("wiki_base");
    await expect(siteUrl).toBeEnabled();
    await siteUrl.fill(WIKI_BASE);
    await siteUrl.blur();
    // The default scope needs spaces or pages; this test is about the
    // credential, so index everything.
    await setupPage.selectTab(SCOPE_EVERYTHING);
    await expect(setupPage.startChecksButton).toBeEnabled({ timeout: 10_000 });

    // The checks are the next step, so the header offers them in place of
    // Create. Its button starts them and brings the checks card into view.
    await expect(setupPage.createConnectorButton).toHaveCount(0);
    await setupPage.scrollToEnd();
    await setupPage.headerStartChecksButton.click();
    await expect(setupPage.checksCard).toBeInViewport();

    await expect(setupPage.createConnectorButton).toBeEnabled({
      timeout: 10_000,
    });
    await expect(setupPage.headerStartChecksButton).toHaveCount(0);
  });

  test("an OAuth credential fills in its authorized site and locks it", async ({
    page,
  }) => {
    const oauthCredentialName = `Confluence OAuth Credential E2E ${Date.now()}`;
    const apiClient = new OnyxApiClient(page.request);
    const oauthCredentialId = await apiClient.createCredential(
      SOURCE,
      oauthCredentialName,
      {
        confluence_access_token: "placeholder",
        confluence_refresh_token: "placeholder",
        wiki_base: WIKI_BASE,
      }
    );
    credentialIds.push(oauthCredentialId);

    const setupPage = new ConnectorSetupPage(page, SOURCE);
    await setupPage.mockChecks();
    await setupPage.goto();
    await expect(setupPage.credentialRow(oauthCredentialId)).toBeVisible({
      timeout: 10_000,
    });

    const siteUrl = setupPage.textField("wiki_base");
    await siteUrl.fill(OTHER_WIKI_BASE);
    await siteUrl.blur();
    await expect(setupPage.credentialRow(oauthCredentialId)).toContainText(
      "Unsupported site domain"
    );

    await siteUrl.fill("");
    await siteUrl.blur();
    await setupPage.selectCredential(oauthCredentialId);

    await expect(siteUrl).toHaveValue(WIKI_BASE);
    await expect(siteUrl).toBeDisabled();
    await setupPage.runChecks();
  });

  test("a failed check that is not required warns before Create and lets it through", async ({
    page,
  }) => {
    const setupPage = new ConnectorSetupPage(page, SOURCE);
    await setupPage.mockChecks({ failedOptionalCheck: true });
    await setupPage.failCreateRequests();
    await setupPage.goto();
    await expect(setupPage.credentialRow(credentialId)).toBeVisible({
      timeout: 10_000,
    });
    await setupPage.selectCredential(credentialId);
    const siteUrl = setupPage.textField("wiki_base");
    await siteUrl.fill(WIKI_BASE);
    await siteUrl.blur();
    await setupPage.selectTab(SCOPE_EVERYTHING);
    await setupPage.runChecks();
    await setupPage.connectorNameInput.fill(`Confluence E2E ${Date.now()}`);

    // The failed check does not block Create, but Create warns of it first.
    await expect(setupPage.createConnectorButton).toBeEnabled();
    // Folded and away from the card, so View Failed Checks has to open it
    // and scroll.
    await setupPage.foldChecksCard();
    await expect(setupPage.checkRow(OPTIONAL_CHECK)).toBeHidden();
    await setupPage.scrollToEnd();
    await setupPage.createConnectorButton.click();
    await expect(setupPage.failedChecksAdvisory).toBeVisible();
    await expect(setupPage.failedChecksAdvisory).toContainText(
      "1 non-required connector check failed."
    );

    await setupPage.viewFailedChecksButton.click();
    await expect(setupPage.failedChecksAdvisory).toBeHidden();
    await expect(setupPage.checkRow(OPTIONAL_CHECK)).toBeInViewport();

    await setupPage.createConnectorButton.click();
    const createRequest = setupPage.waitForCreateRequest();
    await setupPage.createAnywayButton.click();
    expect((await createRequest).method()).toBe("POST");
    await expect(setupPage.failedChecksAdvisory).toBeHidden();
  });
});
