import type { Page } from "@playwright/test";
import type { IntegrationConnectPrompt } from "@tests/e2e/pages/IntegrationConnectPrompt";

const REQUIRED_ENV_VARS = [
  "MCP_OAUTH_CLIENT_ID",
  "MCP_OAUTH_CLIENT_SECRET",
  "MCP_OAUTH_ISSUER",
  "MCP_OAUTH_JWKS_URI",
  "MCP_OAUTH_USERNAME",
  "MCP_OAUTH_PASSWORD",
];

export interface McpOAuthConfig {
  clientId: string;
  clientSecret: string;
  idpUsername: string;
  idpPassword: string;
  appBaseUrl: string;
  appHost: string;
  idpHost: string;
}

/**
 * Read + validate the OAuth env vars the MCP OAuth tests require. Throws if any
 * are missing so the spec fails loudly during setup rather than mid-flow.
 */
export function getMcpOAuthConfig(): McpOAuthConfig {
  const missing = REQUIRED_ENV_VARS.filter((envVar) => !process.env[envVar]);
  if (missing.length > 0) {
    throw new Error(
      `Missing required environment variables for MCP OAuth tests: ${missing.join(
        ", "
      )}`
    );
  }
  const appBaseUrl = process.env.MCP_TEST_APP_BASE || "http://localhost:3000";
  return {
    clientId: process.env.MCP_OAUTH_CLIENT_ID!,
    clientSecret: process.env.MCP_OAUTH_CLIENT_SECRET!,
    idpUsername: process.env.MCP_OAUTH_USERNAME!,
    idpPassword: process.env.MCP_OAUTH_PASSWORD!,
    appBaseUrl,
    appHost: new URL(appBaseUrl).host,
    idpHost: new URL(process.env.MCP_OAUTH_ISSUER!).host,
  };
}

const DEFAULT_USERNAME_SELECTORS = [
  'input[name="identifier"]',
  "#identifier-input",
  'input[name="username"]',
  "#okta-signin-username",
  "#idp-discovery-username",
  'input[id="idp-discovery-username"]',
  'input[name="email"]',
  'input[type="email"]',
  "#username",
  'input[name="user"]',
];

const DEFAULT_PASSWORD_SELECTORS = [
  'input[name="credentials.passcode"]',
  'input[name="password"]',
  "#okta-signin-password",
  'input[type="password"]',
  "#password",
];

const DEFAULT_SUBMIT_SELECTORS = [
  'button[type="submit"]',
  'input[type="submit"]',
  'button:has-text("Sign in")',
  'button:has-text("Log in")',
  'button:has-text("Continue")',
  'button:has-text("Verify")',
];

const DEFAULT_NEXT_SELECTORS = [
  'button:has-text("Next")',
  'button:has-text("Continue")',
  'input[type="submit"][value="Next"]',
];

const DEFAULT_CONSENT_SELECTORS = [
  'button:has-text("Allow")',
  'button:has-text("Authorize")',
  'button:has-text("Accept")',
  'button:has-text("Grant")',
];

function parseSelectorList(
  value: string | undefined,
  defaults: string[]
): string[] {
  if (!value) return defaults;
  return value
    .split(",")
    .map((selector) => selector.trim())
    .filter(Boolean);
}

// Cap every IdP form interaction. Playwright's default action timeout is
// unbounded, so a field/button that never becomes actionable — e.g. a real Okta
// org re-rendering its "Sign in" button mid-submit — makes `click()`/`fill()`
// hang until the whole test times out (observed: a submit click eating the full
// 300s budget). Bounding each action lets it fail fast so the password-retry
// loop and Enter-key fallback can recover, and so per-test retries get real
// budget instead of one long hang.
const IDP_ACTION_TIMEOUT_MS = Number(
  process.env.MCP_OAUTH_IDP_ACTION_TIMEOUT_MS || 15_000
);

export class McpOAuthFlow {
  readonly page: Page;
  readonly config: McpOAuthConfig;
  constructor(page: Page, config: McpOAuthConfig = getMcpOAuthConfig()) {
    this.page = page;
    this.config = config;
  }

  private log(message: string): void {
    console.log(`[mcp-oauth] ${message} url=${this.page.url()}`);
  }

  private isOnHost(url: string, host: string): boolean {
    try {
      return new URL(url).host === host;
    } catch {
      return false;
    }
  }

  private isOnAppHost(url: string): boolean {
    return this.isOnHost(url, this.config.appHost);
  }

  private isOnIdpHost(url: string): boolean {
    return this.isOnHost(url, this.config.idpHost);
  }

  private async fillFirstVisible(
    selectors: string[],
    value: string
  ): Promise<boolean> {
    for (const selector of selectors) {
      if (!this.isOnIdpHost(this.page.url())) return false;
      const locator = this.page.locator(selector).first();
      if ((await locator.count()) === 0) continue;
      let visible = await locator.isVisible().catch(() => false);
      if (!visible) {
        try {
          await locator.waitFor({ state: "visible", timeout: 500 });
          visible = true;
        } catch {
          continue;
        }
      }
      const existing = await locator
        .inputValue()
        .catch(() => "")
        .then((val) => val ?? "");
      if (existing !== value) {
        await locator.fill(value, { timeout: IDP_ACTION_TIMEOUT_MS });
      }
      return true;
    }
    return false;
  }

  private async clickFirstVisible(
    selectors: string[],
    options: { optional?: boolean } = {}
  ): Promise<boolean> {
    for (const selector of selectors) {
      const locator = this.page.locator(selector).first();
      if ((await locator.count()) === 0) continue;
      let visible = await locator.isVisible().catch(() => false);
      if (!visible) {
        try {
          await locator.waitFor({ state: "visible", timeout: 500 });
          visible = true;
        } catch {
          continue;
        }
      }
      try {
        await locator.click({ timeout: IDP_ACTION_TIMEOUT_MS });
        return true;
      } catch (err) {
        if (!options.optional) throw err;
      }
    }
    return false;
  }

  private async waitForAnySelector(
    selectors: string[],
    options: { timeout?: number } = {}
  ): Promise<boolean> {
    const deadline = Date.now() + (options.timeout ?? 5000);
    while (Date.now() < deadline) {
      for (const selector of selectors) {
        const locator = this.page.locator(selector).first();
        if ((await locator.count()) === 0) continue;
        if (await locator.isVisible().catch(() => false)) {
          return true;
        }
      }
      await this.page.waitForTimeout(50);
    }
    return false;
  }

  async performIdpLogin(): Promise<void> {
    const usernameSelectors = parseSelectorList(
      process.env.MCP_OAUTH_TEST_USERNAME_SELECTOR,
      DEFAULT_USERNAME_SELECTORS
    );
    const passwordSelectors = parseSelectorList(
      process.env.MCP_OAUTH_TEST_PASSWORD_SELECTOR,
      DEFAULT_PASSWORD_SELECTORS
    );
    const submitSelectors = parseSelectorList(
      process.env.MCP_OAUTH_TEST_SUBMIT_SELECTOR,
      DEFAULT_SUBMIT_SELECTORS
    );
    const nextSelectors = parseSelectorList(
      process.env.MCP_OAUTH_TEST_NEXT_SELECTOR,
      DEFAULT_NEXT_SELECTORS
    );
    const consentSelectors = parseSelectorList(
      process.env.MCP_OAUTH_TEST_CONSENT_SELECTOR,
      DEFAULT_CONSENT_SELECTORS
    );
    const passwordSelectorString = passwordSelectors.join(",");

    await this.page
      .waitForLoadState("domcontentloaded", { timeout: 1000 })
      .catch(() => {});

    const sawLoginForm = await this.waitForAnySelector(usernameSelectors, {
      timeout: 1000,
    });
    // The mock OIDC IdP has no login page — /authorize auto-issues a code and
    // bounces straight back to the app. If no username field appeared and we've
    // already left the IdP host, there's nothing to drive; return so the caller
    // proceeds to wait for the OAuth callback instead of timing out on a form
    // that will never render. The real-IdP path (form present) is unchanged.
    if (!sawLoginForm && !this.isOnIdpHost(this.page.url())) {
      this.log("performIdpLogin: no login form (auto-issued); skipping");
      return;
    }

    const usernameFilled = await this.fillFirstVisible(
      usernameSelectors,
      this.config.idpUsername
    );
    if (usernameFilled) {
      await this.clickFirstVisible(nextSelectors, { optional: true });
      await this.waitForAnySelector(passwordSelectors, { timeout: 2000 });
    }

    const submitPasswordAttempt = async (): Promise<boolean> => {
      const ready = await this.waitForAnySelector(passwordSelectors, {
        timeout: 8000,
      });
      if (!ready) return false;
      const filled = await this.fillFirstVisible(
        passwordSelectors,
        this.config.idpPassword
      );
      if (!filled) return false;
      const clickedSubmit = await this.clickFirstVisible(submitSelectors, {
        optional: true,
      });
      // A submit can land back on the app; a stray Enter there acts on app controls.
      if (!clickedSubmit && this.isOnIdpHost(this.page.url())) {
        const passwordLocator = this.page
          .locator(passwordSelectorString)
          .first();
        if ((await passwordLocator.count()) > 0) {
          await passwordLocator
            .press("Enter", { timeout: IDP_ACTION_TIMEOUT_MS })
            .catch(() => {});
        } else {
          await this.page.keyboard.press("Enter").catch(() => {});
        }
      }
      await this.page
        .waitForLoadState("domcontentloaded", { timeout: 15000 })
        .catch(() => {});
      return true;
    };

    const hasVisiblePasswordField = async (): Promise<boolean> => {
      const locator = this.page.locator(passwordSelectorString);
      const count = await locator.count();
      for (let i = 0; i < count; i++) {
        if (
          await locator
            .nth(i)
            .isVisible()
            .catch(() => false)
        ) {
          return true;
        }
      }
      return false;
    };

    await submitPasswordAttempt();

    const MAX_PASSWORD_RETRIES = 3;
    for (let retry = 1; retry <= MAX_PASSWORD_RETRIES; retry++) {
      await this.page.waitForTimeout(250);
      if (!this.isOnIdpHost(this.page.url())) break;
      if (!(await hasVisiblePasswordField())) break;
      const success = await submitPasswordAttempt();
      if (!success) break;
    }

    await this.clickFirstVisible(consentSelectors, { optional: true });
    await this.page
      .waitForLoadState("networkidle", { timeout: 10000 })
      .catch(() => {});
  }

  /** Runs an action that opens OAuth in a new tab, signs in there, and waits for the tab to close. */
  async completeFlowInNewTab(action: () => Promise<void>): Promise<void> {
    const tabPromise = this.page
      .context()
      .waitForEvent("page", { timeout: 15_000 });
    await action();
    const tab = await tabPromise;
    try {
      await tab.waitForURL(
        (url) => url.protocol === "https:" || url.protocol === "http:",
        { timeout: 10_000 }
      );
      if (!tab.isClosed() && !this.isOnAppHost(tab.url())) {
        await new McpOAuthFlow(tab, this.config).performIdpLogin();
      }
    } catch (error) {
      if (!tab.isClosed()) throw error;
    }
    if (!tab.isClosed()) await tab.waitForEvent("close", { timeout: 60_000 });
  }

  /** Connects an integration from the chat connect prompt in a new tab. */
  async connectFromPrompt(
    prompt: IntegrationConnectPrompt,
    integrationName: string
  ): Promise<void> {
    await prompt.open();
    await this.completeFlowInNewTab(() =>
      prompt.dialog.startConnect(integrationName)
    );
    await prompt.dialog.expectConnected(integrationName);
    await prompt.dialog.close();
    await prompt.expectHidden();
  }
}
