import { type Locator, type Page, expect } from "@playwright/test";
import { ensureOnboardingComplete } from "@tests/e2e/utils/chatActions";
import { IntegrationCredentialsDialog } from "@tests/e2e/pages/IntegrationCredentialsDialog";

/** One integration of a member at /app/customize/integrations/[id]: the
 * header's Connect or Disconnect, the "..." menu, then the Overview and
 * Actions tabs. */
export class CustomizeIntegrationPage {
  readonly page: Page;
  readonly credentials: IntegrationCredentialsDialog;

  constructor(page: Page) {
    this.page = page;
    this.credentials = new IntegrationCredentialsDialog(page);
  }

  /** Open the app once so a new user finishes onboarding. */
  async openApp(): Promise<void> {
    await this.page.goto("/app");
    await ensureOnboardingComplete(this.page);
  }

  async goto(integrationId: number): Promise<void> {
    await this.page.goto(`/app/customize/integrations/${integrationId}`);
    await this.expectLoaded();
  }

  /** Waits for the integration: the Overview's Sign-in fact shows only once
   * it loaded, not beside the fallback heading of the loading page. */
  async expectLoaded(): Promise<void> {
    await expect(
      this.page
        .locator("[data-main-container]")
        .getByText("Sign-in", { exact: true })
    ).toBeVisible();
  }

  /** Connect also signs in: it opens the sign-in when one is needed. */
  connectButton(integration: string): Locator {
    return this.page.getByRole("button", {
      name: `Connect ${integration}`,
      exact: true,
    });
  }

  disconnectButton(integration: string): Locator {
    return this.page.getByRole("button", {
      name: `Disconnect ${integration}`,
      exact: true,
    });
  }

  /** Clicks Connect in the page header. */
  async startConnect(integration: string): Promise<void> {
    await this.connectButton(integration).click();
  }

  /** Clicks Connect on an OAuth integration and returns the provider's
   * sign-in tab that Onyx opens. */
  async startOAuthConnect(integration: string): Promise<Page> {
    const tab = this.page.context().waitForEvent("page");
    await this.startConnect(integration);
    return tab;
  }

  /** A connected integration has Disconnect; one that is not connected has
   * Connect. */
  async expectConnected(
    integration: string,
    connected: boolean
  ): Promise<void> {
    await expect(
      connected
        ? this.disconnectButton(integration)
        : this.connectButton(integration)
    ).toBeVisible();
    await expect(
      connected
        ? this.connectButton(integration)
        : this.disconnectButton(integration)
    ).toHaveCount(0);
  }

  /** Text on the page, such as a status or the reason the user cannot use
   * the integration. */
  async expectText(text: string): Promise<void> {
    await expect(this.page.getByText(text, { exact: true })).toBeVisible();
  }

  /** Connects with the API key form: fills each field by label and saves. */
  async connectWithCredentials(
    integration: string,
    fields: Record<string, string>
  ): Promise<void> {
    await this.startConnect(integration);
    await this.credentials.submit(fields);
    await this.expectConnected(integration, true);
  }

  /** Connects an integration that needs no sign-in, or disconnects one. */
  async setConnected(integration: string, connected: boolean): Promise<void> {
    // Connect turns the integration on; Disconnect deletes the connection,
    // which also turns it off.
    const response = this.page.waitForResponse(
      (candidate) =>
        new RegExp(
          `/api/integrations/\\d+/${connected ? "enabled" : "connection"}$`
        ).test(new URL(candidate.url()).pathname) &&
        candidate.request().method() === (connected ? "PUT" : "DELETE")
    );
    await (
      connected
        ? this.connectButton(integration)
        : this.disconnectButton(integration)
    ).click();
    expect((await response).ok()).toBeTruthy();
    await this.expectConnected(integration, connected);
  }

  /** Opens the Actions tab, which shows once the integration has actions. */
  async openActionsTab(): Promise<void> {
    const tab = this.page.getByRole("tab", { name: "Actions", exact: true });
    await tab.click();
    await expect(tab).toHaveAttribute("aria-selected", "true");
  }

  /** The Allow, Ask and Blocked choice of one action, on the Actions tab. */
  actionChoice(action: string): Locator {
    return this.page.getByRole("group", {
      name: `How ${action} runs`,
      exact: true,
    });
  }

  /** Saves Allow, or back to Ask, as the user's choice of one action. */
  async setAlwaysAllow(action: string, allow: boolean): Promise<void> {
    await this.openActionsTab();
    const button = this.actionChoice(action).getByRole("button", {
      name: allow ? "Allow" : "Ask",
      exact: true,
    });
    await expect(button).toBeEnabled();
    if ((await button.getAttribute("aria-pressed")) === "true") return;
    const response = this.page.waitForResponse(
      (candidate) =>
        /\/api\/action-policies\/integration\/\d+$/.test(
          new URL(candidate.url()).pathname
        ) && candidate.request().method() === "PUT"
    );
    await button.click();
    expect((await response).ok()).toBeTruthy();
    await expect(button).toHaveAttribute("aria-pressed", "true");
  }

  /** Opens "Share" from the "..." menu and adds one person by email. */
  async shareWith(integration: string, email: string): Promise<void> {
    await this.page
      .getByRole("button", { name: `More actions for ${integration}` })
      .click();
    await this.page
      .getByRole("menuitem", { name: "Share", exact: true })
      .click();
    const dialog = this.page.getByRole("dialog", {
      name: `Share ${integration}`,
    });
    await expect(dialog).toBeVisible();
    await dialog
      .getByPlaceholder("Add users, groups, and accounts")
      .fill(email);
    await this.page.getByRole("option", { name: email }).click();
    const response = this.page.waitForResponse(
      (candidate) =>
        /\/api\/integrations\/\d+\/access$/.test(
          new URL(candidate.url()).pathname
        ) && candidate.request().method() === "PUT"
    );
    await dialog.getByRole("button", { name: "Save", exact: true }).click();
    expect((await response).ok()).toBeTruthy();
    await expect(dialog).toBeHidden();
  }
}
